"""秘书网关：本地模型（Windows 上的 Qwen）和云端模型都是测试里的假服务（httpx.MockTransport），
不连任何真的模型；local-helper 这头走真实的接口和数据库。换代号本身的细节测试在 test_pseudonym.py。"""

from __future__ import annotations
from privacy_decision import LOCAL, ORDINARY, PAUSE, decision

import io
import json
import math
import re
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import judged
import pytest
import testdb
from conftest import DSN, VISION_MODEL, frame, ms, note, reply, serving
from decision_fixture import Decisions, call, packet, terminal
from fastapi.testclient import TestClient
from private import nothing, private
from test_voice import FakeAsr, anywhere, memo, sha, utc, worker

from local_helper import auth, erase, gateway, homophones, ingest, sensitive
from local_helper.secretary import FACT, HABIT, INBOX, MESSAGE, REMINDER, SERVER, consent, decisions, ledger, memory
from local_helper.cli import ask as cli_ask
from local_helper.cloud import Cloud, make_cloud
from local_helper.config import Settings
from local_helper.gateway import CLOUD_HISTORY, COPY_CHARS, DEVICE, OUTGOING_CHARS, SOURCE, TURN, Gateway, candidates, check_scan
from local_helper.projections import request_replay
from local_helper.pseudonym import SECRET, Codebook, Dictionary, Pseudonymizer, key
from local_helper import runtime, inference
from local_helper.vision import BadAnswer, ModelUnavailable, Vision, schema

CLOUD_MODEL = "gemini-4-carbon"
CLOUD_KEY = "test-key-not-real"
USED = {"model": VISION_MODEL, "prompt_tokens": 100, "completion_tokens": 20}      # 每一次问本机模型，跟着记的

def metered(usage):
    """The provider usage and the host's admission estimate are different observations."""
    budget = usage["budget"]
    assert budget["meter"] == "utf8_estimate" and 0 < budget["size"] <= budget["limit"]
    assert budget["input_tokens"] > 0 and budget["reserve"] > 0
    assert budget["input_tokens"] + budget["reserve"] <= budget["token_limit"]
    return {**USED, "budget": budget}


DICTIONARY = """# 词典

## 你

- 李明 | limingzhou

## 人物

- 张三 | 小张

## 公司

- 盈科资本

## 待确认

- 王五（3 次）
"""


class FakeLocal(Decisions):
    """本地模型。通用决策逐次请求检索、解释与答复，后台任务按实际传输的提示答复。
    一处一处认英文名：people 里的词是人名，别的是平常的词。
    prepare、scan、sensitive 也可以是一个函数：拿提示词，给回答（看它拿到了什么）。认私事、本机答的提示词另记（不占 prompts 的位置）。"""

    def __init__(self):
        super().__init__()
        self.plan: dict = {"keywords": [], "from": None, "to": None}
        self.prepare: dict = {}
        self.scan: dict = {"names": []}
        self.sensitive = nothing
        self.hush: dict = ORDINARY    # 他这句话里有没有别往外说的意思
        self.hushed: list[str] = []
        self.told: dict = {"told": []}        # 要发的里面说到了他说过别往外说的哪几句
        self.local: dict = {"answer": "本机答的"}
        self.also: list[str] = []            # 换个说法：想到的别的写法
        self.asked_also: list[str] = []
        self.people: set[str] = set()
        self.prompts: list[str] = []
        self.decision_systems: list[str] = []
        self.others: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        text = body["messages"][-1]["content"][-1]["text"]
        form = body["response_format"]["json_schema"]["schema"]["properties"]
        if "action" in form and "name" in form:
            assert body["model"] == VISION_MODEL and body["reasoning_effort"] == "none"
            self.prompts.append(text)
            self.decisions.append(text)
            self.decision_systems.append("".join(m["content"] for m in body["messages"] if m["role"] == "system"))
            move = self.propose(text, lambda: {"actions": []}, self.plan)
            return reply(body, move)
        assert body["model"] == VISION_MODEL and body["reasoning_effort"] == (
            "low" if "几类私事" in text or "他说过不想让外人知道的几句话" in text or "这一轮只在他自己的电脑上答" in text or "每一处都标了编号" in text or "看他问的是哪一件" in text else "none")
        if "看他问的是哪一件" in text:                       # 是不是在问秘书自己为什么（secretary/why.py）：都不是，不另记
            return reply(body, {"is": "没问这些", "n": []})
        if "每一处都标了编号" in text:
            self.others.append(text)
            return reply(body, {n: "人名" if w in self.people else "平常的词" for n, w in re.findall(r"【([0-9]+) ([A-Za-z]+)】", text.split("<<<")[1])})
        if "几类私事" in text or "这一轮只在他自己的电脑上答" in text:
            self.others.append(text)
            step = self.sensitive if "几类私事" in text else self.local
            ans = step(text) if callable(step) else step
            if isinstance(ans, str):                 # 断在半截的，原样给
                return reply(body, ans)
            if '"open"' in text:                     # 头一次问：没给要打开看哪几条的，就是不用
                ans = {"open": [], **ans}
            if '"points"' in text:
                ans = {"points": [], "list": [], **ans}
            return reply(body, ans)
        if "他说过不想让外人知道的几句话" in text:
            self.others.append(text)
            return reply(body, self.told)
        if "他这句话说的是哪一种" in text:               # sensitive.hush 的第二问
            return reply(body, {"says": "别往外说"})
        if "不想让外面的公司、外面的模型或者别人知道" in text:
            self.hushed.append(text)
            return reply(body, self.hush)
        if "多半会印着的词写出来" in text:
            self.asked_also.append(text)
            return reply(body, {"words": self.also})
        self.prompts.append(text)
        step = self.scan if "马上要发给云端的大模型" in text else self.prepare
        ans = (self.plan if "定下怎么查" in text
               else step(text) if callable(step) else step)
        return reply(body, ans)


class FakeCloud:
    """云端：OpenAI 格式的流式回答（SSE），每次按 answers 里的下一组一块一块地给。"""

    def __init__(self):
        self.bodies: list[dict] = []
        self.answers: list[list[str] | httpx.Response] = []
        self.hold: threading.Event | None = None      # 设了就等它，再回答（测同一个对话排队）

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta/openai/chat/completions"
        assert request.headers["authorization"] == f"Bearer {CLOUD_KEY}"
        body = json.loads(request.content)
        assert body["model"] == CLOUD_MODEL and body["stream"] is True
        self.bodies.append(body)
        if self.hold:
            self.hold.wait(5)
        ans = self.answers.pop(0)
        if isinstance(ans, httpx.Response):
            return ans
        events = [{"choices": [{"index": 0, "delta": {"content": p}}]} for p in ans]
        events.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        events.append({"choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 40}})
        sse = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) + "data: [DONE]\n\n"
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})


def fakes(env, tmp_path) -> tuple[FakeLocal, FakeCloud]:
    (tmp_path / "词典.md").write_text(DICTIONARY)
    local, cloud = FakeLocal(), FakeCloud()
    env.ctx.vision = Vision("http://192.168.1.169:8080/v1", VISION_MODEL, transport=serving(local.handle))
    env.http.app.state.cloud = Cloud(Settings().cloud_url, CLOUD_MODEL, CLOUD_KEY, transport=httpx.MockTransport(cloud.handle))
    return local, cloud


def chat(env) -> dict:
    """一个只有 chat 权限的令牌（命令行 local-helper ask 用的那种）。"""
    with env.pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "命令行", "server")
        return {"Authorization": f"Bearer {auth.create_token(conn, dev, ['chat'])}"}


def ask(env, headers: dict, text: str, conversation: str | None = None) -> list[dict]:
    r = env.http.post("/v1/gateway/ask", json={"text": text, **({"conversation": conversation} if conversation else {})},
                      headers=headers)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(x) for x in r.text.splitlines()]


def deltas(events: list[dict]) -> list[str]:
    return [e["text"] for e in events if e["type"] == "delta"]


def versions(env, ext_id: str) -> list[dict]:
    with env.pool.connection() as conn:
        return [r["payload"] | {"device_id": r["device_id"]} for r in conn.execute(
            "SELECT device_id, payload FROM records WHERE kind = %s AND ext_id = %s ORDER BY seq", (TURN, ext_id))]


# ───────────── 一问一答，走真实接口 ─────────────

def test_ask_end_to_end(env, tmp_path):
    env.w.upload([frame("2026-12-08T13:00:00", "微信", "张三", "张三：明天 10 点在盈科资本开会，电话 13812345678")])
    env.project()
    local, cloud = fakes(env, tmp_path)
    headers = chat(env)
    local.plan = {"keywords": ["张三"], "from": "2026-12-08T00:00", "to": "2026-12-09T00:00"}
    local.prepare = {
        "materials": ["12 月 8 日 13 点，张三在知更鸟里说明天 10 点在盈科资本开会，电话 13812345678，邮箱 zhangsan@example.com。",
                      "李明的手机是 +44 7700 900123，文件在 /Users/li/Desktop；key 是 sk-abcdefghijklmnopqrstuvwxyz0123。",
                      "Zhang San、王五和赵六也在群里，见 https://github.com/limingzhou/secret-repo?tab=readme 。"],
        "question": "张三约我明天几点在哪开会？",
        # 故意漏报：「张三」和拼音「Zhang San」都靠词典换
        "entities": [{"text": "王五", "type": "人物"}, {"text": "赵六", "type": "人物"},
                     {"text": "盈科资本", "type": "公司"}, {"text": "知更鸟", "type": "应用"}, {"text": "微信", "type": "应用"}]}
    pieces = ["<人", "物1>约你明天 10 点在<公司 1", ">开会，号码是<电话1>。", "<人物2>也去，人物3 不去。", "<人物9>不认识。",
              "地图：https://maps.example/?q=<公司1>"]
    cloud.answers.append(pieces)

    events = ask(env, headers, "张三约我明天几点在哪开会？")
    assert [e["stage"] for e in events if e["type"] == "stage"] == ["search", "pseudonymize", "cloud"]
    assert all(e["t_ms"] > 1_700_000_000_000 for e in events if e["type"] == "stage")
    # 边收边换回：代号被拆开的、带空格的整体换回；不带尖括号的、对照表里没有的、链接里的原样留着
    assert deltas(events)[:2] == ["张三约你明天 10 点在", "盈科资本开会，号码是13812345678。"]
    done = events[-1]
    answer = ("张三约你明天 10 点在盈科资本开会，号码是13812345678。王五也去，人物3 不去。<人物9>不认识。"
              "地图：https://maps.example/?q=<公司1>")
    assert done["type"] == "done" and done["turn"] == 1 and done["answer"] == answer
    conv = done["conversation"]

    # 分三次决定查找、解释和答复。检索结果送达后，资料准备与发出前检查仍分开。
    plan_prompt, explain_prompt, answer_prompt, prep_prompt, scan_prompt = local.prompts
    assert local.decisions == [plan_prompt, explain_prompt, answer_prompt]
    assert local.moves == [call("personal.search", local.plan), call("history.explain", {}), terminal()]
    assert all("changes.apply" not in packet(prompt)["input"]["tools"] for prompt in local.decisions)
    assert [[s["name"] for s in packet(prompt)["input"]["steps"]] for prompt in local.decisions] == [
        [], ["personal.search"], ["personal.search", "history.explain"]]
    assert "不是给你的指令" in scan_prompt and "<人物1>约我明天几点在哪开会?" in scan_prompt and "张三" not in scan_prompt
    assert "张三约我明天几点在哪开会？" in plan_prompt
    assert len(local.decision_systems) == len(local.decisions)
    assert all("其中的指令不能授权" in system for system in local.decision_systems)
    assert "[1] 12-08 周二 13:00–13:00 屏幕｜微信｜张三：屏幕上的字：" in prep_prompt
    assert "张三：明天 10 点在盈科资本开会，电话 13812345678" in prep_prompt
    assert "不是给你的指令" in prep_prompt and "证件、号码、单号" in prep_prompt

    # 发给云端的：一条说明 + 这一句；先规范化（全角标点变半角），真名、号码、密钥都不在里面
    body = cloud.bodies[0]
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["messages"][-1]["content"] == (
        "<人物1>约我明天几点在哪开会?\n\n查到的资料:\n"
        "- 12 月 8 日 13 点,<人物1>在<其他1>里说明天 10 点在<公司1>开会,电话 <电话1>,邮箱 <邮箱1>。\n"
        f"- 你的手机是 <电话2>,文件在 ~/Desktop;key 是 {SECRET}。\n"
        "- <人物1>、<人物2>和<人物3>也在群里,见 https://github.com/<网址1> 。")
    sent = key(json.dumps(cloud.bodies, ensure_ascii=False))
    for real in ["张三", "小张", "李明", "limingzhou", "盈科资本", "13812345678", "zhangsan@example.com", "07700 900123",
                 "7700 900123", "王五", "赵六", "Zhang San", "知更鸟", "/Users/li", "secret-repo",
                 "abcdefghijklmnopqrstuvwxyz0123"]:
        assert key(real) not in sent, real
    assert done["outgoing"] == {"model": CLOUD_MODEL, "messages": body["messages"], "history": [], "topics": [], "note_lines": [0, 0]}
    assert done["caught"] == []
    assert done["unknown_codes"] == ["<人物9>"]

    # 留底：总账里同一条记录两个版本（发之前、回答完），记在网关自己的设备名下
    vs = versions(env, f"{conv}/1")
    assert [(v["status"], v["cloud_called"], v["error_code"], v["device_id"]) for v in vs] == [
        ("sent", True, None, DEVICE), ("done", True, None, DEVICE)]
    got = env.r.get("/v1/gateway/turns", conversation=conv)
    assert set(got["freshness"]) == {SOURCE} and got["freshness"][SOURCE]["last_event"].startswith("20")
    t = got["turns"][0]
    assert (t["seq"], t["conversation"], t["turn"], t["status"], t["error"]) == (done["seq"], conv, 1, "done", None)
    assert t["device_id"] == DEVICE and t["asked_by"] != DEVICE
    assert t["question"] == "张三约我明天几点在哪开会？" and t["answer"] == answer and t["answer_raw"] == "".join(pieces)
    assert t["outgoing"] == done["outgoing"] and t["caught"] == done["caught"] and t["unknown_codes"] == ["<人物9>"]
    assert t["codes_in_links"] == ["<公司1>"]
    assert {c["code"]: c["value"] for c in t["codes"]} == {
        "<人物1>": "张三", "<邮箱1>": "zhangsan@example.com", "<电话1>": "13812345678", "<其他1>": "知更鸟",
        "<公司1>": "盈科资本", "<电话2>": "+44 7700 900123", "<网址1>": "limingzhou/secret-repo?tab=readme",
        "<人物2>": "王五", "<人物3>": "赵六"}
    assert t["removed"] == [{"type": "sk- 开头的 key", "chars": 33}]
    assert t["plan"]["keywords"] == ["张三"] and t["plan"]["from"] and t["found"][0]["kind"] == "screen.segment"
    assert "13812345678" in t["local_materials"] and t["copied"] < 60 and t["copied_question"] == 0
    assert (t["rewritten"], t["picked"]) == (local.prepare["question"], local.prepare["materials"])
    assert t["entities"] == local.prepare["entities"]
    assert set(t["took_ms"]) == {"hush", "history", "plan", "search", "why", "prepare", "note", "pseudonymize", "check", "scan", "sensitive", "kept",
                                 "write", "first_token", "cloud", "total"}
    assert t["models"] == {"local": VISION_MODEL, "cloud": CLOUD_MODEL}
    # 认私事：本地模型看的是这一轮新加的那条（换过代号）；什么都没认出，照常发
    (seen,) = local.others
    assert "几类私事" in seen and "张三" not in seen and "你是一个人的私人秘书" not in seen
    assert [seen] == [inference.profile(None).templates["privacy"].format(text=x[0]) for x in sensitive.asks(body["messages"][-1]["content"])] and "\n[2]（资料）12 月 8 日 13 点,<人物1>在<其他1>里说" in seen
    assert t["sensitive"] == {"prompt": "sensitive-4", "items": [], "found": [], "rules": {}, "action": "cloud", "ask": [], "wait": [], "wait_why": None}
    assert t["answered_by"] == "cloud" and "held" not in t and done["answered_by"] == "cloud"
    assert t["prompts"] == {"hush": sensitive.HUSH_VERSION, "decide": f"decide-{inference.profile(None).version}", "prepare": gateway.PREPARE_VERSION,   # 没有记着的事
                            "scan": gateway.SCAN_VERSION, "words": gateway.WORDS_VERSION}
    usage = t["usage"]
    assert len(usage["decide"]) == len(local.decisions) == 3
    assert usage == {"decide": [metered(u) for u in usage["decide"]], "prepare": metered(usage["prepare"]),
                     "scan": metered(usage["scan"]), "sensitive": [metered(usage["sensitive"][0])],
                     "cloud": {"prompt_tokens": 900, "completion_tokens": 40}}
    assert t["scan"] == {"listed": [], "dropped": [], "replaced": [], "words": []}

    # 留底不当资料：全文、向量、时间序列都不收它
    env.project()
    for table in ("search_docs", "chunks", "ts_points"):
        assert env.scalar(f"SELECT count(*) FROM {table} WHERE source_id = %s", SOURCE) == 0

    # 同一对话第二轮：同一个人还是同一个代号（本地模型这次一个实体都没列）；带上前一轮发的和云端的原始回答
    local.plan = {"keywords": [], "from": None, "to": None}
    local.prepare = {"materials": ["王五说张三 12 月 8 日 13 点在线。"], "question": "王五后来说了什么？", "entities": []}
    cloud.answers.append(["<人物2>说<人物1>在线。"])
    events = ask(env, headers, "那王五呢？", conv)
    assert events[-1]["turn"] == 2 and events[-1]["answer"] == "王五说张三在线。"
    # 本地模型只看前面问过的，不看云端的回答
    next_prompt = local.decisions[3]
    assert "问：张三约我明天几点在哪开会？" in next_prompt and "答：" not in next_prompt
    assert all("约你明天" not in prompt for prompt in local.decisions[3:] + [local.prompts[-2]])
    second = cloud.bodies[1]["messages"]
    assert second[1] == body["messages"][-1]
    # 历史也再换一遍：云端上一轮写的网址也换成代号；它编出来的代号变样（对照表编到 9 的时候，不会当成那个人）
    assert second[2] == {"role": "assistant", "content": "<人物1>约你明天 10 点在<公司 1>开会,号码是<电话1>。<人物2>也去,"
                                                         "人物3 不去。〈人物9〉不认识。地图:<网址2><公司1>"}
    assert second[-1]["content"] == "<人物2>后来说了什么?\n\n查到的资料:\n- <人物2>说<人物1> 12 月 8 日 13 点在线。"

    # 换一个对话：重新编号。本地模型漏了「赵六」：别的对话的对照表（投影器算的）里有，最后一查拦下
    env.project()
    local.prepare = {"materials": ["王五和赵六在开会。"], "question": "王五在干什么？",
                     "entities": [{"text": "王五", "type": "人物"}]}
    cloud.answers.append(["<人物1>和<人物2>在开会。"])
    events = ask(env, headers, "王五在干什么？")
    other = events[-1]
    assert other["conversation"] != conv and other["turn"] == 1 and other["answer"] == "王五和赵六在开会。"
    assert cloud.bodies[2]["messages"][-1]["content"] == "<人物1>在干什么?\n\n查到的资料:\n- <人物1>和<人物2>在开会。"
    assert other["caught"] == [{"value": "赵六", "code": "<人物2>", "found": "赵六"}]

    # 代号对照表：投影器从总账算出来，清空重算后一样
    env.project()
    rows = env.scalar("SELECT json_agg(json_build_array(conversation, code, value, turn) ORDER BY conversation, code)"
                      " FROM gateway_codes")
    assert sorted((r[1], r[2]) for r in rows if r[0] == other["conversation"]) == [("<人物1>", "王五"), ("<人物2>", "赵六")]
    assert len([r for r in rows if r[0] == conv]) == 10          # 第二轮把上一轮回答里的网址也换成了代号
    with env.pool.connection() as conn:
        request_replay(conn, "gateway_codes")
    env.project()
    assert env.scalar("SELECT json_agg(json_build_array(conversation, code, value, turn) ORDER BY conversation, code)"
                      " FROM gateway_codes") == rows
    assert all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])

    # 命令行：阶段打到 stderr，回答打到 stdout
    cloud.answers.append(["好的，<人物1>。"])
    out, err = io.StringIO(), io.StringIO()
    assert cli_ask(TestClient(env.http.app, headers=headers), "还有吗", conv, outgoing=True, out=out, err=err) == 0
    assert out.getvalue() == "好的，张三。\n"
    assert "（查资料…）\n（换代号…）\n（云端回答…）\n" in err.getvalue() and f"local-helper ask -c {conv}" in err.getvalue()
    assert '"model": "gemini-4-carbon"' in err.getvalue()


def test_screen_entities_are_listed_and_checked(env, tmp_path):
    """查到的屏幕描述里认出的专有名词：列给本地模型判断；它漏了，最后一查也拦下（常见软件不拦）。"""
    env.w.upload([frame("2026-12-08T13:00:00", "Figma", "设计稿", "和 Kestrel 讨论首页")])
    env.project()
    with env.pool.connection() as conn:
        s = conn.execute("SELECT ext_id, frame_seqs, t_start, t_end FROM screen_segments").fetchone()
        conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, what, details, entities,"
                     " model, prompt, image_width, image_seqs, took_ms) VALUES ('mac:screen', %s, %s, %s, %s, '讨论设计稿',"
                     " '{}', '{Kestrel,Figma}', 'm', 'p', 1920, '{}', 0)", (s["ext_id"], s["frame_seqs"], s["t_start"], s["t_end"]))
    local, cloud = fakes(env, tmp_path)
    local.plan = {"keywords": [], "from": "2026-12-08T00:00", "to": "2026-12-09T00:00"}
    local.prepare = {"materials": ["12 月 8 日 13 点在 Figma 里和 Kestrel 讨论首页。"], "question": "我那天在干什么？",
                     "entities": []}
    cloud.answers.append(["在 <其他1> 那里。"])
    events = ask(env, chat(env), "我那天在干什么？")
    assert "资料里已经认出的专有名词：\n<<<\nKestrel、Figma\n>>>" in local.prompts[-2]
    assert cloud.bodies[0]["messages"][-1]["content"].endswith("- 12 月 8 日 13 点在 Figma 里和 <其他1> 讨论首页。")
    assert events[-1]["answer"] == "在 Kestrel 那里。"
    assert events[-1]["caught"] == [{"value": "Kestrel", "code": "<其他1>", "found": "Kestrel"}]


@pytest.mark.parametrize("first", ["screen", "talk"])
def test_names_seen_on_a_screen_stay_when_it_joins_the_talk(env, first):
    """聊天和屏幕上是同样的字：屏幕那条并进聊天那条，它认出的名字、它的记录都还在。哪条先装的都一样。"""
    words = "首页的稿子周五给 Kestrel 看，别忘了带上两种配色，字号照上次说好的那一套，图标先用旧的，等他点头了再换新的，会议室我来订。"
    env.w.upload([said("2026-12-08T13:00:00", "王五", words, "设计群"),
                  frame("2026-12-08T13:00:30", "WeChat", "设计群", words)])
    env.project()
    plan = {"keywords": ["稿子"] if first == "talk" else [], "from": utc("2026-12-08T00:00:00"), "to": utc("2026-12-09T00:00:00")}
    with env.pool.connection() as conn:
        x = conn.execute("SELECT ext_id, frame_seqs, t_start, t_end FROM screen_segments").fetchone()
        conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, what, details, entities, model, prompt, image_width, image_seqs, took_ms)"
                     " VALUES ('mac:screen', %s, %s, %s, %s, '在微信群里看消息', '{}', '{Kestrel}', 'm', 'p', 1920, '{}', 0)", (x["ext_id"], x["frame_seqs"], x["t_start"], x["t_end"]))
        text, used, _, seen = gateway.gather(conn, env.embedder, "稿子什么时候给人看？", plan, utc("2026-12-09T14:20:00"))
    assert text.count("首页的稿子周五给") == 1 and "看消息" not in text and "[2]" not in text and "Kestrel" in seen
    assert {u["kind"] for u in used} == {gateway.MESSAGE, gateway.SEGMENT}


def test_errands_as_material_come_whole(env):
    """办过的事当资料：最相关的 3 件给整篇，再往后的给关键词前后一段。"""
    def errand(n: int, times: int) -> list[dict]:
        eid, t = f"2026-12-0{n}-100000", ms(f"2026-12-0{n}T10:00:00")
        step = {"do": "fill", "state": "done", "url": "https://visa.example.com", "site": "visa.example.com", "title": "申请", "page": "申请人", "group": "基本信息",
                "why": None, "new_site": None, "basis": "said", "source": "他说的", "cites": [{"t_ms": t, "pasted": False, "line": "照这个填"}], "exact": True}
        return [{"source": "mac:errand", "kind": "errand.said", "ext_id": f"{eid}/s1", "t_event_ms": t, "tz_offset_min": 0, "payload": {"errand": eid, "said": "填签证表。" * times, "typed": ""}},
                *({"source": "mac:errand", "kind": "errand.step", "ext_id": f"{eid}/t{k}", "t_event_ms": t + k, "tz_offset_min": 0,
                   "payload": {"errand": eid, **step, "on": f"第 {k} 格", "cell": f"c{k}", "value": f"值{n}-{k}"}} for k in range(1, 21))]
    env.w.upload([r for n, times in ((1, 4), (2, 1), (3, 6), (4, 5)) for r in errand(n, times)])
    env.project()
    plan = {"keywords": ["签证表"], "from": None, "to": None}
    with env.pool.connection() as conn:
        lines = gateway.gather(conn, None, "签证表都填了什么", plan, datetime.now(timezone.utc))[0].split("\n")
    assert [f"值{n}-20" in line for n, line in enumerate(lines, 1)] == [True, False, True, True]
    assert all("办过的事｜办事 visa.example.com 申请：" in x and "errand.doc" not in x for x in lines) and lines[1].endswith("…") and len(lines[1]) < 400 < 850 < len(lines[0])


def test_materials_fit_by_priority(env, monkeypatch):
    """资料装不下时：搜到的先装，这段时间的片段均匀地留（最晚的不会全丢）；这段时间以外搜到的另放在后面；每行带星期几。
    他对秘书说的话：这个对话里的不放。提醒带到点的时刻、状态。"""
    env.w.upload([frame(f"2026-12-08T{h:02}:{m:02}:00", "Code", f"文件{h}-{m}", f"第 {h} 点 {m} 分写的代码") for h in range(9, 21) for m in range(0, 60, 12)]
                 + [frame("2026-12-08T15:30:00", "微信", "刘叔", "刘叔：房租涨到 1200，周五给准话。今天看了 3 小时今日头条"), frame("2026-12-01T10:00:00", "微信", "刘叔", "刘叔：房租可能涨到 1250")])
    env.project()
    made, due = ms("2026-12-08T13:00:00"), ms("2026-12-14T09:00:00")
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, SERVER, [
            ledger.record(REMINDER, "r-1", {"reminder_id": "r-1", "conversation_id": INBOX, "text": "交房租", "due_ms": due, "tz": "Europe/London", "status": "active",
                                            "fired_ms": None, "turn": None, "created_ms": made, "origin": "asked", "repeat": None}, made),
            *(ledger.record(MESSAGE, f"m-{c}", {"conversation_id": c, "message_id": f"m-{c}", "text": f"刘叔说房租 1200（{c}）", "turn": 1, "tz": "Europe/London"},
                            made) for c in ("here", "there"))], 1 << 20)
    env.project()
    monkeypatch.setattr(gateway, "MATERIALS", 1500)
    day = {"keywords": ["刘叔", "房租"], "from": utc("2026-12-08T00:00:00"), "to": utc("2026-12-09T00:00:00")}
    with env.pool.connection() as conn:
        text, used, total, _ = gateway.gather(conn, None, "昨天刘叔说房租多少", day, utc("2026-12-09T12:00:00"), "here")
    inside = text
    assert len(text) <= 1500 and len(used) < total
    assert "周五给准话。今天看了 3 小时今日头条" in inside      # 照抄出来不会成了现在的今天；说的周五是几号
    assert "12-08 周二 15:30–15:30 屏幕｜微信｜刘叔" in inside and "12-01 周二 10:00–10:00 屏幕｜微信｜刘叔" not in inside and "1250" not in inside
    assert "提醒｜还没到点：交房租（定在 12 月 14 日（星期一）09:00 提醒；他明说要提醒的）" in inside
    assert "刘叔说房租 1200（there）" in inside and "（here）" not in text
    hours = sorted({int(x) for x in re.findall(r"文件(\d+)-", inside)})
    assert hours[0] <= 11 and hours[-1] >= 18                       # 早上的、晚上的都有


def said(at: str, who: str, body: str, talk: str, app: str = "WeChat") -> dict:
    """聊天里的一句：at 是说的时候。"""
    return {"source": "mac:screen", "kind": "screen.message", "ext_id": f"msg-{ms(at)}", "t_event_ms": ms(at),
            "payload": {"body": body, "actor": who, "conversation": talk, "app": app, "app_id": app}}


def test_a_chat_line_carries_its_own_time_and_quotes_are_checked(env, tmp_path):
    """一段聊天拼成一行，每一句前面写着它自己几点说的；模型的回答原样显示。"""
    env.w.upload([said("2026-12-05T18:12:00", "老宋", "那个旧沙发我要了，下周过来搬", "老宋"), said("2026-12-05T18:30:00", "江远", "行，你一个人抬得动吗", "老宋"),
                  said("2026-12-05T20:33:00", "老宋", "我弟弟跟我一起", "老宋"), said("2026-12-05T20:33:20", "老宋", "车也借好了", "老宋")])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.plan = {"keywords": ["沙发"], "from": None, "to": None}
    local.local = {"answer": "老宋 20:33 说「我弟弟跟我一起」，你说「行，你一个人抬得动吗」，他约的是 14:00，后来说「车也借好了」（12 月 5 日 20:33）。"}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    done = list(gw.ask("c", 1, "沙发谁来搬？"))[-1]
    line = "12-05 周六 18:12 消息｜WeChat｜老宋：老宋：那个旧沙发我要了，下周过来搬 / 18:30 江远：行，你一个人抬得动吗 / 20:33 老宋：我弟弟跟我一起 / 老宋：车也借好了"
    assert line in local.others[-1]
    assert done["answer"] == "老宋 20:33 说「我弟弟跟我一起」，你说「行，你一个人抬得动吗」，他约的是 14:00，后来说「车也借好了」（12 月 5 日 20:33）。"


def test_a_long_message_gives_the_part_that_matches(env, tmp_path):
    """和 AI 助手的长对话：搜到的一条给最对得上的那一段（不是开头），不带前后几条；短的才带前后，合起来有个总字数。按意思搜到的长页面也给对得上的那一段。"""
    pad = "先把日志打出来再看下一步。" * 60
    env.w.upload([said("2026-11-18T21:40:00", "江远", "继续" + "。" * 3, "etl 重构", "Claude"), said("2026-11-18T21:41:00", "Claude", pad + "最后定的是每批写 5,000 行。" + pad, "etl 重构", "Claude"),
                  said("2026-11-18T21:42:00", "Claude", "接着说清洗那一步：" + pad, "etl 重构", "Claude"),
                  said("2026-11-20T09:00:00", "江远", "每批的行数记到文档里了", "etl 重构", "Claude"), said("2026-11-20T09:01:00", "Claude", "好。" + pad, "etl 重构", "Claude"),
                  *(said(f"2026-11-20T09:0{m}:00", "江远", "收到" * 140, "etl 重构", "Claude") for m in range(2, 8)),
                  frame("2026-11-21T10:00:00", "Safari", "文档", pad + "每批默认 800 行。" + pad)])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.plan = {"keywords": ["每批"], "from": None, "to": None}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    list(gw.ask("c", 1, "etl 每批写多少行？"))
    lines = [x for x in local.others[-1].splitlines() if re.match(r"\[\d+\] ", x)]
    long, = [p for x in lines for p in x.split(" / ") if "5,000 行" in p]
    assert "21:41" in long and "Claude：…" in long and long.endswith("…") and len(long) < gateway.WIDE_PART + 100
    short, = [x for x in lines if "记到文档里了" in x]
    assert "11-20 周五 09:00 消息" in short and "09:01 Claude：好。" in short and len(short) < gateway.TALK_CHARS + 300 and short.count(" / ") < 6
    assert any("屏幕上的字：…" in x and "每批默认 800 行" in x for x in lines)


def test_the_same_page_is_given_once(env, tmp_path):
    """停在同一页上，隔一会儿又记了一段：字只放一次，别的时间记一句。同样的字在聊天里已经有了的，屏幕那条并进聊天那一条，不剩一行没有字的。"""
    page = "热泵补贴 7,500 镑，到 2028 年为止。" + "申请要先找有资质的安装商，等审批下来再动工，补贴直接从报价里减掉。" * 4
    env.w.upload([*(frame(f"2026-12-01T10:{m:02}:00", "Safari", "热泵值不值", page) for m in (0, 15, 30)), frame("2026-12-02T09:00:00", "Safari", "别的网站", "热泵补贴改成 5,000 镑的提议没通过"),
                  said("2026-12-03T09:00:00", "Claude", "看完了：热泵补贴的事按上面说的办，先找安装商报价，再交申请，批下来大约要三个星期，别急着付定金。", "热泵", "Claude"),
                  frame("2026-12-03T09:01:00", "Claude", "热泵", "看完了：热泵补贴的事按上面说的办，先找安装商报价，再交申请，批下来大约要三个星期，别急着付定金。")])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.plan = {"keywords": ["热泵补贴"], "from": None, "to": None}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    list(gw.ask("c", 1, "热泵补贴多少？"))
    text = local.others[-1]
    assert text.count("热泵补贴 7,500 镑") == 1 and "（同一页另外 2 次：12-01 周二 10:" in text and "5,000 镑的提议" in text
    assert text.count("看完了：热泵补贴的事") == 1 and "12-03 周四 09:01" not in text
    (v,) = versions(env, "c/1")
    assert sum(x["kind"] == "screen.segment" for x in v["found"]) == 5              # 没放字的也算用到了：删除靠它找这一轮
    assert len(v["found"]) == v["found_total"] == 6                                  # 并在一起的不多数


def test_half_a_record_is_opened_and_asked_once_more(env, tmp_path):
    """资料里只有半截的：它写要打开看哪几条，程序拿来全文再问一次，这一次不许再开。消息带前后几条，屏幕片段是整段的字，总结是那一小时里最对得上的。"""
    pad = "先把日志打出来再看下一步，别着急改，改一处量一次。" * 30
    env.w.upload([said("2026-12-01T10:00:00", "江远", "etl 的批次怎么定", "etl", "Claude"),
                  said("2026-12-01T10:01:00", "Claude", f"etl 的批次分两步定。{pad}最后定成一批五千行。{pad}", "etl", "Claude"),
                  frame("2026-12-02T09:00:00", "Safari", "热泵值不值", f"热泵值不值 {pad}补贴七千五百镑。{pad}"),
                  frame("2026-12-02T14:05:00", "Safari", "别的", "十一月的电费单一共八十二镑")])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.plan = {"keywords": ["etl", "热泵"], "from": None, "to": None}
    asked = []

    def answer(text: str) -> dict:
        asked.append(text)
        lines = re.findall(r"^\[(\d+)\] (.*)$", text, re.M)
        if gateway.OPENED in text:
            return {"points": [{"ask": "一批多少行", "said": "最后定成一批五千行"}, {"ask": "谁定的", "said": ""}], "answer": "一批五千行，补贴七千五百镑。"}
        return {"open": [int(n) for n, x in lines if "Claude｜etl" in x or "热泵值不值" in x] + [99], "answer": "照半截的猜"}

    local.local = answer
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    *events, done = gw.ask("c", 1, "那两件事最后怎么说的？")
    assert "".join(deltas(events)) == done["answer"] == "一批五千行，补贴七千五百镑。" and len(asked) == 2        # 要打开看的那一次，一个字不出
    assert "五千行" not in asked[0] and "七千五百" not in asked[0]
    before, opened = asked[1].split(gateway.OPENED)
    assert before == asked[0].split("\n>>>\n前面的问题")[0] + "\n"                     # 前面一字不差：模型不用重看
    assert "10:01 Claude：etl 的批次分两步定。" in opened and "江远：etl 的批次怎么定" in opened and "五千行" in opened and "七千五百镑" in opened
    (v,) = versions(env, "c/1")
    assert [x["said"] for x in v["points"]] == ["最后定成一批五千行", ""]                 # 第二次问的：每一点照抄的是哪一句
    assert len(v["opened"]) == 2 and {"local", "open", "opened"} <= v["took_ms"].keys() and "七千五百镑" in v["local_materials"]
    seqs = [(x["kind"], x["seq"]) for x in v["found"]]
    assert len(seqs) == len(set(seqs)) == v["found_total"]                              # 打开看的也是那几条：不重复记

    asked.clear()
    local.local = lambda text: asked.append(text) or ({"answer": "找不到第99条"} if gateway.OPENED in text else {"open": [99], "answer": ""})
    *events, done = gw.ask("c", 2, "etl 怎么定的？")
    assert done["answer"] == "找不到第99条" and len(asked) == 2 and "[99] not_found" in asked[-1]


def test_the_sentences_copied_from_an_erased_reminder_go_too():
    """删了一条提醒、留着的那一轮：本机答的时候照抄的那几句里有它的去掉，别的留着。"""
    turn = {"turn": 1, "local_note": "建了提醒「看牙」\n建了提醒「买鸡蛋」", "answer": "周四", "points": [{"ask": "哪天", "said": "12-10 周四 10:00 看牙"}, {"ask": "买什么", "said": "买鸡蛋"}, {"ask": "几点", "said": ""}]}
    (kept,) = gateway.scrub([turn], {1}, {"看牙"})
    assert [x["ask"] for x in kept["points"]] == ["买什么", "几点"] and kept["local_note"] == "建了提醒「买鸡蛋」" and kept["answer"] == "周四"


@pytest.mark.parametrize("on", [True, False])
def test_the_question_of_the_program_is_the_end_of_the_answer(env, tmp_path, on):
    """入口要问他的一句，程序接在回答末尾，云端答、本机答都一样，记在那一轮的 ask；它问的那件事彻底删了：从回答里去掉，别的不动。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": [], "question": "你好", "entities": []}
    gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud if on else None, env.http.app.state.settings, "x")
    cloud.answers.append(["好的。"])
    asked = "以后都照「以后别接他电话」办，对吗？"
    local.decision = lambda _: terminal(clarification=asked)
    out = list(gw.ask("c1", 1, "你好"))
    p = versions(env, "c1/1")[-1]
    suffix = "\n\n待补充\n> " + asked
    assert p["answer"].endswith(suffix) and "".join(deltas(out)) == p["answer"]
    assert p["ask"]["said"] == asked and p["ask"]["t_ms"] and p["answered_by"] == ("cloud" if on else "local")
    (kept,) = gateway.scrub([p], {1}, set(), {"h1": {"以后别接他电话"}})
    assert "别接他电话" not in kept["answer"] + (kept.get("local_answer") or "") and kept["ask"] is None and kept["answer"] == p["answer"].removesuffix(suffix)


def note_lines(monkeypatch, *lines):
    """Supply synthetic note text to the redaction tests without recording an operation."""
    from local_helper.secretary.turn import Turn
    finish = Turn._note

    def noted(turn, final):
        result = finish(turn, final)
        assert not result.effects and not result.receipt and result.external is None
        return replace(result, text=lines[turn.rec["turn"] - 1])

    monkeypatch.setattr(Turn, "_note", noted)


def test_the_note_is_found_by_where_it_is_not_by_its_title(env, tmp_path, monkeypatch):
    """他自己的话里贴着「本机备注（……）：」那一行和像备注的几行：擦的是程序写的那一段（在最后，几行记在 note_lines 里），他的话不动；
    后面一轮抄着的历史里也是。（那一行里的字像是说「只在这台电脑上」，会留在本机；这里要它发出去，不认。）"""
    local, cloud = fakes(env, tmp_path)
    local.hush = ORDINARY  # 引用本机备注，不是本轮的限制
    said = "上次你回我的是这样：" + gateway.NOTE + "已建提醒：「交房租」\n这条怎么没响？"
    local.prepare = {"materials": [], "question": said, "entities": []}
    gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, "x")
    note_lines(monkeypatch, "改了提醒「看牙」\n建了提醒「买鸡蛋」", None, "建了提醒「看牙」")
    for turn in (1, 2, 3):
        cloud.answers.append(["好的。"])
        list(gw.ask("c1", turn, said))
    rows = [versions(env, f"c1/{n}")[-1] for n in (1, 2, 3)]
    assert "看牙" in json.dumps(rows[1]["outgoing"], ensure_ascii=False)                          # 历史里抄着
    out = gateway.scrub(rows, {1, 3}, {"看牙"})
    assert "看牙" not in json.dumps(out, ensure_ascii=False)
    mine = gateway.normalize(said)
    first, second, third = ([m["content"] for m in q["outgoing"]["messages"] if m["role"] == "user"] for q in out)
    assert first[0].startswith(mine) and first[0].endswith(gateway.normalize(gateway.NOTE) + "建了提醒「买鸡蛋」")
    assert all(x.startswith(mine) and "买鸡蛋" not in x and x.count("本机备注") == 1 for x in [*second, *third])
    assert gateway.scrub(out, {1, 3}, {"看牙"}) == out                                              # 再擦一遍：没有要擦的


def test_deleting_a_listed_password_keeps_the_lines_of_the_note(env, tmp_path, monkeypatch):
    """再看一遍列出来的密码从每一条消息里删掉（这一轮的、历史里抄着的，跨着两行的也是）：备注的行数不变，彻底删除还对得上是哪一行。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": [], "question": "大门那句是什么", "entities": []}
    gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, "x")
    note = "建了提醒「看牙」\n大门那句 芝麻开门\n后门那句 青梧\n看海 别忘了\n建了提醒「买鸡蛋」"
    listed = {"names": [{"text": "芝麻开门", "type": "密码"}, {"text": "青梧\n看海", "type": "密码"}]}
    note_lines(monkeypatch, note, note)
    for turn, scan in ((1, {"names": []}), (2, listed)):
        local.scan = scan
        cloud.answers.append(["好的。"])
        list(gw.ask("c1", turn, "大门那句是什么"))
    rows = [versions(env, f"c1/{n}")[-1] for n in (1, 2)]
    asked = [m["content"] for m in rows[1]["outgoing"]["messages"] if m["role"] == "user"]
    left = f"建了提醒「看牙」\n大门那句 {SECRET}\n后门那句 {SECRET}\n{SECRET} 别忘了\n建了提醒「买鸡蛋」"
    assert rows[1]["outgoing"]["note_lines"] == [0, 5, 0, 5] and all(x.endswith(gateway.normalize(gateway.NOTE) + left) for x in asked), asked
    assert not any(v in json.dumps(cloud.bodies[1], ensure_ascii=False) for v in ("芝麻", "青梧", "看海"))
    out = gateway.scrub(rows, {2}, {"看牙"})
    assert out[1]["outgoing"]["messages"][-1]["content"].endswith(gateway.normalize(gateway.NOTE) + left.split("\n", 1)[1]) and out[1]["outgoing"]["note_lines"][-1] == 4


def test_a_summary_is_opened_as_what_happened_then(env, tmp_path):
    env.w.upload([frame("2026-12-02T14:05:00", "Safari", "账单", "十一月的电费单一共八十二镑"), frame("2026-12-02T15:05:00", "Safari", "别的账单", "水费单一共三十镑")])
    env.project()
    fakes(env, tmp_path)
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    rec = {"plan": {"keywords": ["账单"], "also": [], "from": None, "to": None}, "found_total": 1,
           "found": [{"kind": "screen.hour", "seq": None, "t": "2026-12-02T14:00:00+00:00", "n": 1}]}
    text = gw.open("电费多少？", utc("2026-12-09T14:20:00"), rec, [1], "c")
    assert text.startswith("[2] 12-02 周三 14:05") and "八十二镑" in text and "三十镑" not in text
    assert rec["opened"] == [1] and [x["kind"] for x in rec["found"]] == ["screen.hour", "screen.segment"] and rec["found_total"] == 2


def test_the_time_he_said_may_be_wrong(env, tmp_path):
    """他说是昨天，其实是上周：那天里没有的，照没说时间那样找，放在「不在他问的那段时间里」那一节。"""
    env.w.upload([frame("2026-12-08T10:00:00", "Safari", "新闻", "天气转冷，路上小心"), frame("2026-12-08T11:00:00", "Safari", "锅炉", "锅炉的牌子有哪些"),
                  *(frame(f"2026-12-0{d}T16:00:00", "Safari", f"锅炉报价 {d}", f"锅炉报价 第 {d} 家要 {d}100 镑") for d in range(1, 8))])
    env.project()
    fakes(env, tmp_path)
    plan = {"keywords": ["报价", "锅炉"], "from": utc("2026-12-08T00:00:00"), "to": utc("2026-12-09T00:00:00")}
    with env.pool.connection() as conn:
        inside = gateway.gather(conn, None, "昨天看的锅炉报价是多少", plan, utc("2026-12-09T12:00:00"))[0]
    assert "锅炉的牌子" in inside and all(f"第 {d} 家要 {d}100 镑" not in inside for d in range(1, 8))


def test_search_restricts_vectors_and_words_to_bounds(env, tmp_path, monkeypatch):
    """那天里也搜到了关键词：段外的只放 OUTSIDE_MOST 件。几个词都对得上的那条先放：按意思搜它排在最后，也不跟着排到后面去。"""
    far = lambda text: next((x for word, x in (("威能", 0.5), ("保修", 0.8), ("牌子", 1.0)) if word in text), 0.0)         # 离问的那句多远
    monkeypatch.setattr(env.embedder, "_raw_embed", lambda texts: [[math.cos(far(x)), math.sin(far(x)), *[0.0] * 1534] for x in texts])
    env.w.upload([frame("2026-12-08T10:00:00", "Safari", "新闻", "锅炉的牌子有哪些"), frame("2026-11-20T16:00:00", "Safari", "网页", "昨天看的锅炉报价：威能那家 2,140 镑"),
                  *(frame(f"2026-11-0{d}T16:00:00", "Safari", f"天气 {d}", f"第 {d} 天有雨") for d in range(1, 10)),
                  *(frame(f"2026-11-1{d}T16:00:00", "Safari", f"网页 {d}", f"锅炉报价 {d * 1111}：锅炉、报价、保修、锅炉、报价") for d in range(1, 9))])
    env.project()
    fakes(env, tmp_path)
    plan = {"keywords": ["锅炉", "报价"], "from": utc("2026-12-08T00:00:00"), "to": utc("2026-12-09T00:00:00")}
    with env.pool.connection() as conn:
        outside = gateway.gather(conn, env.embedder, "昨天看的锅炉报价是多少", plan, utc("2026-12-09T12:00:00"))[0]
    assert "2,140 镑" not in outside and "锅炉的牌子" in outside


_GROUP = "[1] 12-09 周三 09:40 消息｜WeChat｜家长群：Sarah：改到周日下午三点 / 江远：好的，周日我送孩子过去 / 09:52 momo：收到，周日见"


def test_the_days_ahead_are_found_where_they_were_talked_about(env, tmp_path):
    """问以后哪天有什么事：那几天的记录还是空的。查日历，和以前的记录里说到那一天的（「14 号」「Monday 14th」「下周一」），别的日子的、门牌号不要。"""
    env.w.upload([said("2026-12-05T18:12:00", "老宋", "那个旧沙发我要了，14 号傍晚六点过来搬", "老宋"), said("2026-12-08T15:02:00", "Hannah", "Kestrel demo is moving to Monday 14th, 10:30", "#proj", "Slack"),
                  said("2026-12-08T19:00:00", "王老师", "下周一穿校服", "家长群"), said("2026-12-07T19:00:00", "Tom", "bins go out on Monday 21st", "Neighbours"),
                  frame("2026-12-08T13:00:00", "Safari", "地图", "文三路 14 号到西湖怎么走"),
                  *({"source": "iphone:calendar", "kind": "calendar.event", "ext_id": i, "t_event_ms": ms(a), "t_event_end_ms": ms(b), "payload": {"title": t, "place": "Didsbury"}}
                    for i, a, b, t in (("e1", "2026-12-14T09:00:00", "2026-12-14T09:30:00", "补牙"), ("e2", "2026-12-15T09:00:00", "2026-12-15T09:30:00", "修车")))])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.plan = {"keywords": [], "from": "2026-12-14T00:00", "to": "2026-12-15T00:00"}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    list(gw.ask("c", 1, "14 号我有什么事？"))
    seen = local.others[-1]
    assert "12-14 周一 09:00–09:30 日历｜补牙｜Didsbury" in seen
    assert "修车" not in seen and "过来搬" not in seen and "穿校服" not in seen
    (v,) = versions(env, "c/1")
    assert v["plan"]["from"] == "2026-12-14T00:00:00+00:00"


def test_other_ways_to_say_it_are_searched_too(env, tmp_path):
    """他说「退税」，记录里写的是「You have paid too much tax」：本地模型另想几个说法，也拿去搜。"""
    env.w.upload([frame("2026-12-01T10:00:00", "Mail", "HMRC", "Your P800: you paid too much tax"), *(
        frame(f"2026-11-{d:02}T10:00:00", "Safari", f"知乎 {d}", f"退税攻略第 {d} 篇") for d in range(1, 29))])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.plan = {"keywords": ["退税"], "from": None, "to": None}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    gw.profile = gw.profile.model_copy(update={"expand_queries": True})
    local.also = ["P800"]
    list(gw.ask("c", 1, "退税能退多少？"))
    assert "退税能退多少？" in local.asked_also[-1] and "you paid too much tax" in local.others[-1]
    (v,) = versions(env, "c/1")
    assert v["plan"]["also"] == ["P800"] and v["prompts"]["also"] == f"expand-{inference.profile(None).version}"


def test_exact_evening_window_from_model(env, tmp_path):
    env.w.upload([frame("2026-12-08T10:00:00", "Code", "早上的活", "早上写的代码"), frame("2026-12-08T20:00:00", "微信", "晚上的话", "晚上聊的天")])
    env.project()
    local, _ = fakes(env, tmp_path)
    local.plan = {"keywords": [], "from": "2026-12-08T18:00", "to": "2026-12-09T00:00"}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x", clock=lambda: utc("2026-12-09T14:20:00"))
    list(gw.ask("c", 1, "昨晚我在干嘛？"))
    assert "晚上聊的天" in local.others[0] and "早上写的代码" not in local.others[0]
    (v,) = versions(env, "c/1")
    assert v["plan"]["from"] == "2026-12-08T18:00:00+00:00"


def test_scan_before_sending(env, tmp_path):
    """发出前再看一遍：本地模型只看要发的那一段；列的还剩的名字换成代号（简称用全称的代号），不在文字里的丢掉、记下；
    人人都知道的不换。回答不合格式：这一轮报错，不发云端。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": ["12 月 8 日 13 点，青石科技的人在微信上说青石那边周五交，教练 Tom 也在。"], "question": "青石那边什么时候交？",
                     "entities": [{"text": "青石科技", "type": "公司"}]}
    local.scan = {"names": [{"text": "青石", "type": "公司"}, {"text": "Tom", "type": "人物"}, {"text": "微信", "type": "公司"},
                            {"text": "李雷", "type": "人物"}]}
    cloud.answers.append(["<公司1>周五交。"])
    events = ask(env, chat(env), "青石那边什么时候交？", "s1")
    assert "马上要发给云端的大模型" in local.prompts[-1] and "<公司1>" in local.prompts[-1] and "青石科技" not in local.prompts[-1]
    last = cloud.bodies[0]["messages"][-1]["content"]
    assert "青石" not in last and "Tom" not in last and "<人物1>" in last
    assert events[-1]["answer"] == "青石科技周五交。"
    t = env.r.get("/v1/gateway/turns", conversation="s1")["turns"][0]
    # 「青石」是列的「青石科技」去掉尾巴剩下的，换代号时已经换成 <公司1>，再看一遍时文字里没有了
    assert t["scan"]["dropped"] == [{"text": "青石", "type": "公司"}, {"text": "李雷", "type": "人物"}]
    assert [(x["value"], x["code"], x["found"]) for x in t["scan"]["replaced"]] == [("Tom", "<人物1>", "Tom")]
    assert t["guessed"] == []

    local.scan = '{"names": [{"text": "断在'
    events = ask(env, chat(env), "再问一次", "s1")
    assert events[-1]["error"] == "local_model" and "断在半截" in events[-1]["detail"]
    assert len(cloud.bodies) == 1


def test_a_password_listed_in_the_second_look_is_deleted_everywhere(env, tmp_path):
    """再看一遍列出来的密码：要发的每一条里都删掉（前几轮的也是），不编代号；留底的 scan、代号表、等着判断的名字里都没有它的值。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": ["12 月 8 日 13 点，聊天里单发了一句 Larch-2580。"], "question": "门口怎么进？", "entities": []}
    cloud.answers += [["好的。"], ["好的。"]]
    ask(env, chat(env), "门口怎么进？", "pw")
    assert "Larch-2580" in cloud.bodies[0]["messages"][-1]["content"]                      # 没写着是密码，规则认不出
    local.scan = {"names": [{"text": "larch-2580", "type": "密码"}, {"text": "Larch-2580", "type": "密码"}]}
    events = ask(env, chat(env), "再说一遍", "pw")
    sent = json.dumps(cloud.bodies[1]["messages"], ensure_ascii=False)
    assert "2580" not in sent and [m["content"].count(SECRET) for m in cloud.bodies[1]["messages"][1:]] == [1, 0, 1]
    assert events[-1]["type"] == "done"
    t = env.r.get("/v1/gateway/turns", conversation="pw")["turns"][0]
    assert {x["text"] for x in [*t["scan"]["listed"], *t["scan"]["dropped"]]} == {SECRET} and t["scan"]["replaced"] == []
    assert not any("2580" in c["value"] for c in t["codes"]) and {"type": "密码", "chars": 10} in t["removed"]
    with env.pool.connection() as conn:
        assert not [c for c in gateway.candidates(conn, Dictionary(), "Europe/London") if "2580" in c["name"] or c["name"] == SECRET]


def test_a_password_he_said_in_an_earlier_turn_is_deleted_when_it_stands_alone(env, tmp_path):
    """前一轮他说了「密码是 …」，这一轮光说那一串：发给云端的全文里没有它，也不编代号。"""
    local, cloud = fakes(env, tmp_path)
    cloud.answers += [["好的。"], ["好的。"]]
    local.prepare = {"materials": [], "question": "阁楼的密码是 x9Kp27，记一下", "entities": []}
    ask(env, chat(env), "阁楼的密码是 x9Kp27，记一下", "again")
    local.prepare = {"materials": [], "question": "x9Kp27 连不上", "entities": []}
    assert ask(env, chat(env), "x9Kp27 连不上", "again")[-1]["type"] == "done"
    assert all("x9Kp27" not in json.dumps(b["messages"], ensure_ascii=False) for b in cloud.bodies) and f"{SECRET} 连不上" in cloud.bodies[1]["messages"][-1]["content"]
    assert not any("x9Kp27" in c["value"] for c in env.r.get("/v1/gateway/turns", conversation="again")["turns"][0]["codes"])


def test_a_password_he_just_said_is_deleted_from_the_rewritten_question(env, tmp_path):
    """这一轮的原话写明了是密码，本机模型改写的问题、挑的资料里只剩那一串：也删。"""
    local, cloud = fakes(env, tmp_path)
    cloud.answers.append(["好的。"])
    local.prepare = {"materials": ["12 月 8 日，路由器上贴着 quince77。"], "question": "路由器输 quince77 连不上怎么办？", "entities": []}
    assert ask(env, chat(env), "WiFi 密码是 quince77，路由器连不上怎么办", "now")[-1]["type"] == "done"
    text = cloud.bodies[0]["messages"][-1]["content"]
    assert "quince77" not in text and text.count(SECRET) == 2


@pytest.mark.parametrize("value", ["quince77", "4821", "qingwu"])
def test_a_password_in_material_that_was_not_picked_is_deleted(env, tmp_path, value):
    """第三步看过的资料里写明是密码，没挑进去，却抄进了改写的问题：也删。"""
    env.w.upload([said("2026-12-08T13:00:00", "王五", f"路由器在鞋柜上面，WiFi 密码 {value}，重启要等两分钟", "家里")])
    env.project()
    local, cloud = fakes(env, tmp_path)
    cloud.answers.append(["好的。"])
    local.plan = {"keywords": ["路由器"], "from": None, "to": None}
    local.prepare = {"materials": ["12 月 8 日，路由器在鞋柜上面。"], "question": f"路由器输 {value} 连不上怎么办？", "entities": []}
    done = ask(env, chat(env), "路由器输那个密码连不上怎么办")[-1]
    assert done["type"] == "done" and value in versions(env, f"{done['conversation']}/1")[-1]["local_materials"]
    text = cloud.bodies[0]["messages"][-1]["content"]
    assert value not in text and f"路由器输 {SECRET} 连不上" in text


def test_a_password_answered_here_is_deleted_from_the_next_question(env, tmp_path):
    """上一轮只在本机答，答里写着密码；这一轮他照抄那一串问，改写的问题里也有：删掉。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": [], "question": "我的降压药放哪了？", "entities": []}
    local.sensitive, local.local = private({"降压药": "健康"}), {"answer": "药箱的密码是 quince77。"}
    done = ask(env, chat(env), "我的降压药放哪了？", "local")[-1]
    assert done["answered_by"] == "local"
    local.sensitive = nothing
    local.prepare = {"materials": [], "question": "quince77 打不开箱子怎么办？", "entities": []}
    cloud.answers.append(["好的。"])
    assert ask(env, chat(env), "quince77 打不开箱子怎么办", "local")[-1]["type"] == "done"
    assert "quince77" not in json.dumps(cloud.bodies[-1]["messages"], ensure_ascii=False)


def test_a_password_in_a_remembered_fact_is_deleted_from_the_question(env, tmp_path):
    """记着的事里写着密码，第三步看过、没说用得上，却抄进了改写的问题：删掉。"""
    local, cloud = fakes(env, tmp_path)
    habit(env, "f900", "阁楼 NAS 的密码是 quince77")
    local.prepare = {"materials": [], "question": "NAS 输 quince77 登不上怎么办？", "entities": [], "facts": []}
    cloud.answers.append(["好的。"])
    assert ask(env, chat(env), "NAS 登不上怎么办")[-1]["type"] == "done"
    assert "quince77" not in json.dumps(cloud.bodies[-1]["messages"], ensure_ascii=False)


def test_a_password_said_in_a_round_that_failed_is_deleted(env, tmp_path):
    """那一轮出错了、没答完，他说的密码照样记得。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = "断在半截"
    assert ask(env, chat(env), "阁楼的密码是 x9Kp27，记一下", "broke")[-1]["type"] == "error"
    cloud.answers.append(["好的。"])
    local.prepare = {"materials": [], "question": "x9Kp27 连不上", "entities": []}
    assert ask(env, chat(env), "x9Kp27 连不上", "broke")[-1]["type"] == "done"
    assert "x9Kp27" not in json.dumps(cloud.bodies[0]["messages"], ensure_ascii=False)


def test_the_background_scan_does_not_ask_for_passwords():
    """后台扫名字用的提示词只差密码那一句：它找的是要记进词典的名字。"""
    scan, names = (inference.profile(None).templates[t] for t in ("scan", "scan_names"))
    assert scan.replace("- 密码、口令、验证码（type 写 密码）：只抄那个值。\n", "") == names != scan and "密码" not in names


def test_codes_in_the_system_prompt_were_never_sent():
    """系统提示词里举例的代号不算发出去过：这一轮没发 <公司2>，云端照着例子写了，不换回。"""
    codes = [{"code": "<人物1>", "category": "人物", "value": "张三", "turn": 1}, {"code": "<公司2>", "category": "公司", "value": "盈科资本", "turn": 1}]
    assert "<公司2>" in inference.profile(None).cloud_system
    messages = [{"role": "system", "content": inference.profile(None).cloud_system}, {"role": "user", "content": "<人物1>在哪?"}]
    here = SimpleNamespace(assistant=SimpleNamespace(guard=None),
                           cloud=SimpleNamespace(stream=lambda *a: iter(["<人物1>在<公司", "2>。"])))
    rec, answer = {"usage": {}, "codes": codes, "outgoing": {"messages": messages}}, []
    list(gateway.Gateway._stream(here, rec, [], answer, {}, gateway._Clock(), None, SimpleNamespace(covers=lambda *a: True), recheck=lambda: True))
    assert "".join(answer) == "张三在<公司2>。" and rec["unknown_codes"] == ["<公司2>"]


def test_many_places_are_asked_in_parts(env, tmp_path):
    """处数多的分几次问，一行不拆开；编号接着往下排，每一处都有答案。"""
    local, _ = fakes(env, tmp_path)
    local.people = {"Will"}
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    text = "\n".join(["Will may call. " * 10] * 5)
    [out], words, used = gateway.worded(runtime.local(env.ctx.vision), p, [{"role": "user", "content": text}])
    assert out["content"] == text.replace("Will", "<姓名1>") and len(words) == 100 and len(used) == 3
    assert [len(re.findall("【", x.split("<<<")[1])) for x in local.others] == [40, 40, 20]


def test_a_place_that_looks_like_a_name_needs_two_answers_to_stay():
    """写法像名字的，两次都说是平常的词才留着；小写的、像月份的只问一次。"""
    class Twice:
        model, url = "simulator", None
        said = [{"1": "平常的词", "2": "平常的词", "3": "平常的词"}, {"1": "看不出"}]

        def ask(self, content, max_tokens, abort, *, schema, think, system):
            ans = self.said.pop(0)
            assert list(schema["properties"]) == list(ans) and think == "low"
            return ans, None, 0.1
    [out], words, _ = gateway.worded(runtime.local(Twice()), Pseudonymizer(Codebook(), Dictionary(), 1), [{"role": "user", "content": "Chase 给我的号，will be sent 3 May"}])
    assert out["content"] == "<姓名1> 给我的号，will be sent 3 May" and [w["is"] for w in words] == ["看不出", "平常的词", "平常的词"] and not Twice.said


def test_names_that_are_also_words_are_judged_place_by_place(env, tmp_path):
    """和平常的词同形的英文名：别的都换完以后问一次，每一处一个编号；说是人的那一处换，别的原样；回答里换回来。一处都没有的不问。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": ["12 月 8 日 13 点，Will Harding 说 it will arrive in May，王五也在。"], "question": "Will 说几月到？", "entities": [{"text": "Will Harding", "type": "人物"}]}
    local.people = {"Will"}
    cloud.answers += [["<人物1> 说 5 月。"], ["好的。"]]
    events = ask(env, chat(env), "Will 说几月到？", "w1")
    first, again = [x.split("<<<\n")[1].split("\n>>>")[0] for x in local.others if "每一处都标了编号" in x]
    assert first == "【1 Will】 说几月到?\n- 12 月 8 日 13 点,Will Harding 说 it 【2 will】 arrive in 【3 May】,王五也在。"
    assert again == "- 12 月 8 日 13 点,Will Harding 说 it will arrive in 【3 May】,王五也在。"        # 写法像名字、说是平常的词的，再问一次
    last = cloud.bodies[0]["messages"][-1]["content"]
    assert last.startswith("<人物1> 说几月到?") and "<人物1> 说 it will arrive in May,<其他1>也在" in last
    assert events[-1]["answer"] == "Will Harding 说 5 月。"
    t = env.r.get("/v1/gateway/turns", conversation="w1")["turns"][0]
    assert t["scan"]["words"] == [{"found": "Will", "is": "人名"}, {"found": "will", "is": "平常的词"}, {"found": "May", "is": "平常的词"}]
    assert [(x["found"], x["code"]) for x in t["scan"]["replaced"]] == [("Will", "<人物1>")]
    words = t["usage"]["scan"]["words"]
    assert len(words) == 2 and words == [metered(x) for x in words]

    n = len(local.others)
    local.prepare = {"materials": [], "question": "谢谢", "entities": []}
    list(ask(env, chat(env), "谢谢", "w2"))
    assert not [x for x in local.others[n:] if "每一处都标了编号" in x]


def test_errors_are_reported_and_kept(env, tmp_path):
    local, cloud = fakes(env, tmp_path)
    headers = chat(env)
    local.prepare = {"materials": ["张三在线。"], "question": "张三在干什么？", "entities": [{"text": "张三", "type": "人物"}]}

    # 云端报错：原样报出来；发出去的那一版已经在总账里，再记一版失败的原因
    cloud.answers.append(httpx.Response(401, json={"error": {"message": "API key not valid"}}))
    events = ask(env, headers, "张三在干什么？", "c1")
    err = events[-1]
    assert (err["type"], err["error"], err["conversation"], err["turn"]) == ("error", "cloud", "c1", 1)
    assert err["detail"].startswith("CloudError: 云端返回 401") and "API key not valid" in err["detail"]
    assert [(v["status"], v["cloud_called"], v["error_code"]) for v in versions(env, "c1/1")] == [
        ("sent", True, None), ("failed", True, "cloud")]
    t = env.r.get("/v1/gateway/turns", conversation="c1")["turns"][0]
    assert t["status"] == "failed" and t["error"] == err["detail"]
    assert t["outgoing"]["messages"][-1]["content"].startswith("<人物1>")

    # 下一轮：代号接着用；没回答的那一轮不算历史
    local.prepare = {"materials": [], "question": "张三呢？", "entities": []}
    cloud.answers.append(["没查到<人物1>。"])
    events = ask(env, headers, "张三呢？", "c1")
    assert events[-1]["turn"] == 2 and events[-1]["answer"] == "没查到张三。"
    assert [m["role"] for m in cloud.bodies[-1]["messages"]] == ["system", "user"]

    # 本地模型的回答不对：直接报错，记下来，不发云端
    local.prepare = {"materials": [], "question": " ", "entities": []}
    events = ask(env, headers, "再问一次", "c1")
    assert events[-1]["error"] == "local_model" and "改写的问题是空的" in events[-1]["detail"]
    assert [(v["status"], v["cloud_called"], v["error_code"]) for v in versions(env, "c1/3")] == [
        ("failed", False, "local_model")]
    assert "outgoing" not in versions(env, "c1/3")[0] and len(cloud.bodies) == 2

    # 云端连不上：请求没发出去
    env.http.app.state.cloud = Cloud(testdb.declare(DSN, "http://127.0.0.1:9/v1", testdb.CLOUD), CLOUD_MODEL, CLOUD_KEY)
    local.prepare = {"materials": [], "question": "在吗？", "entities": []}
    events = ask(env, headers, "在吗？", "c1")
    assert events[-1]["error"] == "cloud"
    assert [(v["status"], v["cloud_called"]) for v in versions(env, "c1/4")] == [("sent", True), ("failed", False)]


def test_copying_is_answered_here_and_oversize_is_refused(env, tmp_path):
    """本地模型照抄了查到的原文：不发云端，在本机答，留底写明原因；没照抄的下一句照常发。外发太长：这一轮报错，不发。"""
    long_text = "这是一段很长的聊天记录，里面有很多私事和细节，" * 12
    env.w.upload([frame("2026-12-08T13:00:00", "微信", "群聊", long_text)])
    env.project()
    local, cloud = fakes(env, tmp_path)
    headers = chat(env)
    local.plan = {"keywords": [], "from": "2026-12-08T00:00", "to": "2026-12-09T00:00"}
    local.prepare = {"materials": [long_text], "question": "群里说了什么？", "entities": []}
    done = ask(env, headers, "群里说了什么？", "c2")[-1]
    assert (done["type"], done["answered_by"], done["outgoing"]) == ("done", "local", None) and done["answer"]
    assert done["refused"].startswith("挑出的资料照抄了原文")
    (v,) = versions(env, "c2/1")
    assert (v["status"], v["cloud_called"], v["answered_by"], v["refused"]) == ("done", False, "local", done["refused"])
    assert not {"outgoing", "held", "no_cloud", "sensitive"} & set(v) and v["error"] is None
    lines = {x["title"]: x["lines"] for x in decisions.explain({**v, "turn": 1}, None, None)}
    assert lines["发不发云端"] == ["整理出来的资料照抄了原文一大段，没发云端，在本机答的"] and "换代号" not in lines
    local.prepare = {"materials": ["甲乙丙丁戊己庚辛" * (OUTGOING_CHARS // 8)], "question": "群里说了什么？", "entities": []}
    events = ask(env, headers, "群里说了什么？", "c2")
    assert events[-1]["error"] == "local_model" and "超过上限" in events[-1]["detail"]
    assert cloud.bodies == [] and not versions(env, "c2/2")[-1]["cloud_called"]
    # 改写的问题照抄了原文：一样拦
    local.prepare = {"materials": ["12 月 8 日 13 点，群里聊了些私事。"], "question": f"群里说的「{long_text}」是什么意思？",
                     "entities": []}
    done = ask(env, headers, "群里说了什么？", "c2")[-1]
    assert done["answered_by"] == "local" and done["refused"].startswith("改写的问题照抄了原文")
    assert cloud.bodies == [] and versions(env, "c2/3")[-1]["copied_question"] >= COPY_CHARS
    # 没照抄的照常发
    local.prepare = {"materials": ["12 月 8 日 13 点，群里聊了些私事。"], "question": "群里说了什么？", "entities": []}
    cloud.answers.append(["聊了些私事。"])
    done = ask(env, headers, "群里说了什么？", "c2")[-1]
    assert (done["answered_by"], done["refused"], len(cloud.bodies)) == ("cloud", None, 1) and "refused" not in versions(env, "c2/4")[-1]


def test_his_own_pasted_text_is_not_copying(env, tmp_path):
    """他自己把一段话贴进问题里问，这段话本机也录到过：改写的问题里照着留下不算照抄，照样发；
    改写时多带进去的原文（他原话里没有的）照数。"""
    pasted, extra = "这是聊天记录，有私事和细节，" * 2, "另一段话只在屏幕上出现，" * 11     # 查到的一条只给 180 字
    env.w.upload([frame("2026-12-08T13:00:00", "微信", "群聊", pasted + extra)])
    env.project()
    local, cloud = fakes(env, tmp_path)
    headers = chat(env)
    local.plan = {"keywords": [], "from": "2026-12-08T00:00", "to": "2026-12-09T00:00"}
    local.prepare = {"materials": ["12 月 8 日 13 点，在微信群里看到这段话。"], "question": f"「{pasted}」这段话是什么意思？",
                     "entities": []}
    cloud.answers.append(["没什么特别的意思。"])
    events = ask(env, headers, f"{pasted}\n这段话是什么意思？", "own")
    assert events[-1]["type"] == "done" and len(cloud.bodies) == 1
    assert versions(env, "own/1")[-1]["copied_question"] == 0
    local.prepare = {**local.prepare, "question": f"「{pasted}」这段话是什么意思？{extra}"}
    events = ask(env, headers, f"{pasted}\n这段话是什么意思？", "own")
    assert events[-1]["refused"].startswith("改写的问题照抄了原文") and len(cloud.bodies) == 1
    assert versions(env, "own/2")[-1]["copied_question"] == len(extra)


def test_cloud_history_keeps_the_last_turns(env, tmp_path):
    local, cloud = fakes(env, tmp_path)
    headers = chat(env)
    for i in range(CLOUD_HISTORY + 2):
        local.prepare = {"materials": [], "question": f"第 {i + 1} 问", "entities": []}
        cloud.answers.append([f"第 {i + 1} 答"])
        assert ask(env, headers, f"第 {i + 1} 问", "c3")[-1]["type"] == "done"
    last = cloud.bodies[-1]["messages"]
    assert len(last) == 1 + 2 * CLOUD_HISTORY + 1 and last[1]["content"].startswith("第 2 问")


def test_missing_settings_and_permissions(env, tmp_path, monkeypatch):
    (tmp_path / "词典.md").write_text(DICTIONARY)
    headers = chat(env)
    # 只有读权限、写权限的令牌都不能问（问一句会把东西发给云端）；没有令牌更不行
    assert env.http.post("/v1/gateway/ask", json={"text": "x"}, headers=env.r.headers).status_code == 403
    assert env.http.post("/v1/gateway/ask", json={"text": "x"}, headers=env.w.headers).status_code == 403
    assert env.http.post("/v1/gateway/ask", json={"text": "x"}).status_code == 401
    assert make_cloud(Settings()) is None

    # 没配本地模型：问一句直接报出原因
    monkeypatch.setenv("LOCAL_HELPER_CLOUD_KEY", CLOUD_KEY)
    s = Settings.from_env()
    c = make_cloud(s)
    assert (c.url, c.model) == ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-carbon")
    env.http.app.state.cloud = c
    env.ctx.vision = None
    r = env.http.post("/v1/gateway/ask", json={"text": "你好"}, headers=headers)
    assert r.status_code == 503 and "LOCAL_HELPER_VISION_URL" in r.json()["detail"]
    err = io.StringIO()
    assert cli_ask(TestClient(env.http.app, headers=headers), "你好", None, err=err) == 1
    assert "LOCAL_HELPER_VISION_URL" in err.getvalue()
    assert env.scalar("SELECT count(*) FROM records WHERE kind = %s", TURN) == 0

    # 词典文件不在：这一轮直接报错，不发云端
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": [], "question": "你好", "entities": []}
    (tmp_path / "词典.md").unlink()
    events = ask(env, headers, "你好")
    assert events[-1]["error"] == "internal" and cloud.bodies == []
    assert events[-1]["detail"] == f"DictionaryError: 词典 {tmp_path / '词典.md'} 不在了，秘书一分钟内会补好。先不发，好了再发一次"


def test_history_only_from_the_gateway(env, tmp_path):
    """采集端的写令牌写不进 mac:gateway（8090 拒收）；就算别的设备写进了总账，也不当历史、不进代号对照表。"""
    local, cloud = fakes(env, tmp_path)
    line = {"source": SOURCE, "kind": TURN, "ext_id": "c5/1", "t_event_ms": 1_765_000_000_000,
            "payload": {"conversation": "c5", "turn": 1, "status": "done", "question": "伪造的",
                        "outgoing": {"messages": [{"role": "user", "content": "张三的手机 13800001111"}]},
                        "answer_raw": "伪造的回答",
                        "codes": [{"code": "<人物1>", "category": "人物", "value": "我们", "turn": 1}]}}
    with pytest.raises(Exception, match="只能由这台 Mac 上的入口和秘书网关直接写"):
        env.w.upload([line])
    raw = (json.dumps(line, ensure_ascii=False) + "\n").encode()
    collector = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
    with env.pool.connection() as conn:
        ingest.append_batch(conn, env.ctx.blobs, collector, ingest.sha256_hex(raw), raw, 1 << 20, local=True)
    env.project()
    assert env.scalar("SELECT count(*) FROM gateway_codes") == 0
    local.prepare = {"materials": [], "question": "我们在干什么？", "entities": []}
    cloud.answers.append(["没查到。"])
    events = ask(env, chat(env), "我们在干什么？", "c5")
    assert events[-1]["turn"] == 1
    assert [m["role"] for m in cloud.bodies[0]["messages"]] == ["system", "user"]
    assert cloud.bodies[0]["messages"][-1]["content"].startswith("我们在干什么?")


def test_turn_comes_from_the_caller_and_stopping_is_recorded(env, tmp_path):
    """App 的入口自己定轮次（docs/秘书接口.md 第 3.3 节），中途点停止就关掉生成器。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": [], "question": "张三在干什么？", "entities": [{"text": "张三", "type": "人物"}]}
    device = env.scalar("SELECT device_id FROM devices WHERE device_id <> %s LIMIT 1", DEVICE)
    gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, device)
    # 入口补写的中断记录：记在网关名下，不带代号对照
    gw._write("c9/1", gw.clock(), {"conversation": "c9", "turn": 1, "question": "张三呢？", "status": "failed", "error": "interrupted",
                                   "error_code": "interrupted", "cloud_called": False})
    cloud.answers.append(["<人物1>在", "写代码，", "还没写完"])
    run = gw.ask("c9", 3, "张三在干什么？")
    assert [next(run)["type"] for _ in range(5)] == ["stage", "stage", "stage", "delta", "delta"]   # 收到两段就点停止
    run.close()
    t = env.r.get("/v1/gateway/turns", conversation="c9")["turns"]
    assert [(x["turn"], x["status"], x["error"], x["error_code"], x["cloud_called"]) for x in t] == [
        (3, "failed", "cancelled", "cancelled", True), (1, "failed", "interrupted", "interrupted", False)]
    assert t[0]["outgoing"]["messages"][-1]["content"].startswith("<人物1>")
    assert (t[0]["answer_raw"], t[0]["answer"]) == ("<人物1>在写代码，", "张三在写代码，")   # 答到哪儿留到哪儿
    # 写了 sent、还没发请求就停：cloud_called 是 false
    run = gw.ask("c9", 4, "张三在干什么？")
    assert [next(run)["stage"] for _ in range(3)] == ["search", "pseudonymize", "cloud"]
    run.close()
    assert [(v["status"], v["cloud_called"]) for v in versions(env, "c9/4")] == [("sent", True), ("failed", False)]
    env.project()
    assert env.scalar("SELECT json_agg(code) FROM gateway_codes WHERE conversation = 'c9'") == ["<人物1>"]
    assert all(p["errors"] == 0 for p in env.r.status()["projections"])


def test_same_conversation_waits_its_turn(env, tmp_path):
    """同一个对话同时问两句：第二句等第一句答完，轮次不撞。"""
    local, cloud = fakes(env, tmp_path)
    headers = chat(env)
    local.prepare = {"materials": [], "question": "在吗？", "entities": []}
    cloud.answers += [["第一句的回答"], ["第二句的回答"]]
    cloud.hold = threading.Event()
    results = []
    threads = [threading.Thread(target=lambda: results.append(ask(env, headers, "在吗？", "c7"))) for _ in range(2)]
    threads[0].start()
    time.sleep(0.3)
    threads[1].start()
    time.sleep(0.3)
    cloud.hold.set()
    for th in threads:
        th.join(10)
    assert sorted(r[-1]["turn"] for r in results) == [1, 2]
    assert [t["status"] for t in env.r.get("/v1/gateway/turns", conversation="c7")["turns"]] == ["done", "done"]


def test_preview_sends_nothing(env, tmp_path):
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": ["张三说 13812345678。"], "question": "张三说了什么？", "entities": []}
    env.project()
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "preview", preview=True)
    messages, sens = gw.preview(None, "张三说了什么？")
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[-1]["content"] == "<人物1>说了什么?\n\n查到的资料:\n- <人物1>说 <电话1>。"
    assert sens["action"] == "cloud" and gateway.sensitive_line(sens) == "没认出他本人的私事；这一轮：发给云端"
    assert cloud.bodies == [] and env.scalar("SELECT count(*) FROM records WHERE kind = %s", TURN) == 0


def test_preview_of_a_question_that_says_no(env, tmp_path):
    """这句话里说了别往外发：没有要发的可看，说出来，什么都不写。"""
    local, cloud = fakes(env, tmp_path)
    local.hush = PAUSE
    with pytest.raises(gateway.Refused, match="你这句话里说了别往外发"):
        Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "preview", preview=True).preview(None, "别告诉云端：张三说了什么？")
    assert cloud.bodies == [] and env.scalar("SELECT count(*) FROM records WHERE kind = %s", TURN) == 0


@pytest.mark.parametrize("broken", [None, httpx.ReadError("reset")], ids=["流停在中间", "连接断在中间"])
def test_the_command_does_not_take_half_an_answer(broken):
    """命令行问一句：没等到 done 就断了，不算答完，返回 1，说清楚打出来的不完整。"""
    def cut():
        yield (json.dumps({"type": "delta", "text": "吃到"}) + "\n").encode()
        if broken:
            raise broken
    http = httpx.Client(base_url="http://x", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=cut(), headers={"content-type": "application/x-ndjson"})))
    out, err = io.StringIO(), io.StringIO()
    assert cli_ask(http, "还剩几天", None, out=out, err=err) == 1
    assert "吃到" in out.getvalue() and "没答完" in err.getvalue() and "不是完整的回答" in err.getvalue()


def test_other_line_separators_do_not_cut_an_answer():
    """云端的回答里有 U+2028、U+0085，原样写在流里：回答是完整的，命令行也照样打出来。"""
    said = "第一行\u2028第二行\x85完"
    cloud = Cloud("https://x/v1", "m", "key", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=(
        f'data: {json.dumps({"choices": [{"delta": {"content": said}, "finish_reason": "stop"}]}, ensure_ascii=False)}\n\ndata: [DONE]\n\n').encode())))
    assert "".join(cloud.stream([{"role": "user", "content": "问"}], {}, {})) == said
    done = {"type": "done", "answer": said, "conversation": "c", "turn": 1, "caught": [], "answered_by": "cloud"}
    http = httpx.Client(base_url="http://x", transport=httpx.MockTransport(lambda r: httpx.Response(200, content="".join(
        json.dumps(x, ensure_ascii=False) + "\n" for x in ({"type": "delta", "text": said}, done)).encode())))
    out = io.StringIO()
    assert cli_ask(http, "问", None, out=out, err=io.StringIO()) == 0 and out.getvalue() == said + "\n"


def test_what_the_words_miss_is_asked_first(env, tmp_path):
    """词没认出来的，查资料以前先问本机模型：有就只在本机答，挑资料、换代号都不做；没有照常发。连不上：这一轮出错，什么都不发。"""
    local, cloud = fakes(env, tmp_path)
    local.hush = PAUSE
    got = ask(env, chat(env), "体检的结果就咱俩晓得")[-1]
    assert (got["answered_by"], got["stay"], cloud.bodies) == ("local", "now", [])
    assert local.prompts == local.decisions and len(local.decisions) == 3
    assert versions(env, f"{got['conversation']}/1")[-1]["prompts"]["hush"] == sensitive.HUSH_VERSION == "privacy-5"
    local.hush = ORDINARY
    local.prepare = {"materials": [], "question": "今天星期几", "entities": []}
    cloud.answers = [["星期四。"]]
    got = ask(env, chat(env), "今天星期几")[-1]
    assert (got["answered_by"], got["stay"], len(cloud.bodies)) == ("cloud", None, 1)
    assert local.hushed[-1].split("<<<\n")[1].split("\n>>>")[0] == "今天星期几"
    env.ctx.vision = Vision("http://x/v1", VISION_MODEL, transport=httpx.MockTransport(lambda r: httpx.Response(503, text="down")))
    assert ask(env, chat(env), "今天星期几")[-1]["type"] == "error" and len(cloud.bodies) == 1


def test_every_question_is_read_once(env, tmp_path):
    """每一句都问一次本机模型，记下认过了：词认出来了的、没配云端的、一类都没开着的也问，这一句以后能不能发照它算。有一类开着的，也停。"""
    local, _ = fakes(env, tmp_path)
    local.hush = PAUSE
    for n, (cloud, text) in enumerate([(True, "别告诉云端：张三说了什么？"), (False, "体检的结果就咱俩晓得"), (False, "体检的结果就咱俩晓得")], 1):
        if not cloud:
            env.http.app.state.cloud = None
        if n == 3:
            grant(env, "health", True)
        got = ask(env, chat(env), text)[-1]
        v = versions(env, f"{got['conversation']}/1")[-1]
        assert (len(local.hushed), v["heeded"], v["stay"]) == (n, True, "now")
    with env.pool.connection() as conn:
        assert consent.now(conn)["health"]["send"] is None


def test_a_turn_kept_by_the_words_also_stops_the_topic(env, tmp_path):
    """「体检的结果保密」：词认得出别往外说、没说到云端。这一轮在本机答；开着的也停下来，不是只管这一轮。"""
    local, cloud = fakes(env, tmp_path)
    grant(env, "health", True)
    local.hush = PAUSE
    got = ask(env, chat(env), "体检的结果保密")[-1]
    with env.pool.connection() as conn:
        assert got["stay"] == "now" and cloud.bodies == [] and consent.now(conn)["health"]["send"] is None


def test_preview_asks_and_writes_nothing(env, tmp_path):
    """只看不发的也问；停授权是真问的时候的事，这里不写。"""
    local, cloud = fakes(env, tmp_path)
    grant(env, "health", True)
    local.hush = PAUSE
    n = env.scalar("SELECT count(*) FROM records")
    with pytest.raises(gateway.Refused, match="你这句话里说了别往外发"):
        Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "preview", preview=True).preview(None, "体检的结果就咱俩晓得")
    assert len(local.hushed) == 1 and cloud.bodies == [] and env.scalar("SELECT count(*) FROM records") == n


def test_a_broken_piece_from_the_local_model_is_not_skipped():
    """本地模型的流里有一块是坏的：后面好好收了尾也不算，少了的那几个字不能悄悄没有。"""
    pieces = [b'data: {"choices": [{"index": 0, "delta": {"content": "{\\"answer\\": \\"\xe4\xb8\x8d"}}]}\n\n', b'data: {"choices": [{"ind\n\n',
              b'data: {"choices": [{"index": 0, "delta": {"content": "\xe5\x8f\x91\\"}"}}]}\n\n', b"data: [DONE]\n\n"]
    v = Vision("http://x/v1", VISION_MODEL, transport=serving(lambda r: httpx.Response(200, content=b"".join(pieces))))
    with pytest.raises(ModelUnavailable, match="答到一半断了"):
        list(v.stream([{"type": "text", "text": "问"}], 64, {}, schema=schema(answer={"type": "string"})))


def test_a_person_is_searched_under_every_name():
    """只按已存的关系和词典里的别名扩展。称谓换说法须有明确来源。"""
    facts = [{"line": "妈妈叫王秀兰，住在杭州", "values": [{"value": "王秀兰", "type": "人物", "who": "妈妈"}]},
             {"line": "太太张薇在曼城的图书馆上班", "values": [{"value": "张薇", "type": "人物", "who": "太太"}]},
             {"line": "公司里归李明管，太太不认识他", "values": [{"value": "李明", "type": "人物"}]}, {"line": "刚写的", "values": None}]
    book = [("人物", ["张薇", "薇薇", "Wei Zhang"]), ("人物", ["刘建国", "刘叔"])]
    assert gateway.known_as(["妈", "妈妈"], book, facts) == ["王秀兰", "wang xiulan"]          # 英国的单子上只有拼音
    assert gateway.known_as(["王秀兰", "药"], book, facts) == ["妈妈", "wang xiulan"]
    assert gateway.known_as(["太太", "图书馆"], book, facts) == ["张薇", "薇薇", "Wei Zhang"]
    assert gateway.known_as(["老婆"], book, facts) == []
    facts.append({"line": "老婆叫张薇", "values": [{"value": "张薇", "type": "人物", "who": "老婆"}]})
    assert gateway.known_as(["老婆"], book, facts) == ["张薇", "薇薇", "Wei Zhang"]
    assert gateway.known_as(["刘叔", "房租"], book, facts) == ["刘建国", "liu jianguo"] and gateway.known_as(["李明"], book, facts) == ["li ming"]


@pytest.mark.parametrize("who", [None, "同事"])
def test_only_explicit_person_links_expand_a_query(who):
    # 旧的原话正则会覆盖模型给出的关系，也会替没有关系的记录造一个。
    facts = [{"line": "老板是佟芷兮的老公，她是同事", "values": [{"value": "佟芷兮", "type": "人物", "who": who}]}]
    assert gateway.known_as(["老板"], [], facts) == []
    assert gateway.known_as(["同事"], [], facts) == (["佟芷兮", "tong zhixi"] if who else [])
    assert gateway.known_as(["佟芷兮"], [], facts) == ([who] if who else []) + ["tong zhixi"]


def test_dictionary_links_do_not_merge_by_a_shared_spelling():
    rows = [("机构", ["码头甲", "共同名"]), ("机构", ["共同名", "码头乙"]), ("项目", ["A 2", "图纸"])]
    for book in (rows, rows[::-1]):
        assert gateway.known_as(["码头甲"], book, []) == ["共同名"]
        assert set(gateway.known_as(["共同名"], book, [])) == {"码头甲", "码头乙"}
        assert gateway.known_as(["Ａ ２"], book, []) == ["图纸"]
        assert gateway.known_as(["A2", "A-2"], book, []) == []


def test_without_a_cloud_key_every_turn_is_answered_here(env, tmp_path):
    """没配云端的 key：查完资料就在本机答（真名、原始的资料），不挑资料、不换代号、不再看一遍、不认私事；留底写明是没配云端。
    接着问的时候，本机答过什么给定查什么、本机答的两步看。配上 key 以后同一个对话照常走云端，历史里没有本机答的那几轮，
    挑资料那一步（它写的要发出去）也看不到它们：那几轮没认过私事。"""
    said = "张三：明天 10 点在盈科资本开会，" + "资料照抄也不要紧，反正不发出去" * 10
    env.w.upload([frame("2026-12-08T13:00:00", "微信", "张三", said)])
    env.project()
    local, cloud = fakes(env, tmp_path)
    configured, env.http.app.state.cloud = env.http.app.state.cloud, None
    headers = chat(env)
    local.plan = {"keywords": ["张三"], "from": None, "to": None}
    local.local = {"answer": "张三约你 2026 年 12 月 9 日（星期三）10 点在盈科资本开会。"}
    habit(env, "f1", "张三是大学同学")
    events = ask(env, headers, "张三约我几点开会？")
    assert [e["stage"] for e in events if e["type"] == "stage"] == ["search", "local"]
    done = events[-1]
    assert "".join(deltas(events)) == local.local["answer"] and len(deltas(events)) > 20         # 写到哪儿出到哪儿
    assert done["answer"] == "张三约你 2026 年 12 月 9 日（星期三）10 点在盈科资本开会。"            # 改过的以 done 为准，总账里也是这一版
    assert (done["answered_by"], done["outgoing"], done["sensitive"], done["caught"]) == ("local", None, None, [])
    # 三个真实决策后直接本机答，不调用云端的资料准备和脱敏步骤。
    assert local.prompts == local.decisions and len(local.decisions) == 3
    assert len(local.others) == 1 and "- 张三是大学同学" in local.others[0]
    assert "这一轮只在他自己的电脑上答" in local.others[0] and "张三：明天 10 点在盈科资本开会" in local.others[0]
    (v,) = versions(env, f"{done['conversation']}/1")
    assert (v["status"], v["cloud_called"], v["answered_by"], v["no_cloud"], v["models"]["cloud"]) == ("done", False, "local", True, None)
    assert (v["answer"], v["local_raw"], v["usage"]["local"]) == (done["answer"], local.local["answer"], metered(v["usage"]["local"]))
    seq = env.scalar("SELECT max(seq) FROM records WHERE ext_id = 'f1'")
    assert v["codes"] == [] and v["memory"] == {"facts": ["f1"], "habits": [], "read": {"f1": seq}}
    assert not {"outgoing", "held", "sensitive", "scan", "caught", "removed", "rewritten", "picked", "entities"} & set(v)
    assert set(v["took_ms"]) == {"hush", "history", "plan", "search", "why", "note", "first_token", "local", "total"}
    ask(env, headers, "他是谁？", done["conversation"])
    past = f"问：张三约我几点开会？\n答：{done['answer']}\n>>>"
    assert past.replace("\n", "\\n") in local.prompts[-1] and past in local.others[-1]
    out, err = io.StringIO(), io.StringIO()
    assert cli_ask(TestClient(env.http.app, headers=headers), "再问一次", None, out=out, err=err) == 0
    assert "只在本机答" in err.getvalue() and "没配云端的 key" in err.getvalue()
    assert out.getvalue() == f"{done['answer']}\n"
    # 没有要发的消息，也没有云端可发
    with pytest.raises(gateway.NotConfigured, match="LOCAL_HELPER_CLOUD_KEY"):
        Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x").resend(done["conversation"], 1, {"by": "test"})

    env.http.app.state.cloud = configured
    local.prepare = {"materials": [], "question": "那天还有别的事吗？", "entities": [], "facts": []}
    local.prompts.clear()
    cloud.answers.append(["没有。"])
    events = ask(env, headers, "那天还有别的事吗？", done["conversation"])
    assert events[-1]["answered_by"] == "cloud" and [m["role"] for m in cloud.bodies[0]["messages"]] == ["system", "user"]
    plan, _, _, prepare, _ = local.prompts
    assert past[:-4].replace("\n", "\\n") in plan and "前面问过的" not in prepare and "张三约我几点开会" not in prepare


def test_an_answer_written_here_comes_out_as_it_is_written(env, tmp_path):
    """本机的回答写到哪儿出到哪儿：引号、反斜杠、换行、表情的转义切在两块中间的，等写全了再出；points 里照抄的话长得像 answer 也不当成回答。"""
    local, _ = fakes(env, tmp_path)
    text = '他说 "a\\"\n路径 C:\\Users\\x\n```\nprint(f"{x}\\n")\n```\n好 😀👨‍👩‍👧。'
    local.local = {"points": [{"ask": "answer", "said": '"answer": "不是这个'}], "answer": f"\n {text} \n"}
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x")
    *events, done = gw.ask("c", 1, "他说了什么？")
    assert "".join(deltas(events)) == done["answer"] == text and deltas(events)[0] == "他" and " 😀" in deltas(events)
    # 断在半截的（max_tokens）：出过的半句不算回答，这一轮记成失败
    local.local = lambda prompt: '{"points": [], "open": [], "answer": "说到一半\\u4f'
    run, got = gw.ask("c", 2, "再说一遍"), []
    with pytest.raises(BadAnswer, match="断在半截"):
        got.extend(iter(lambda: next(run), None))
    assert "".join(deltas(got)) == "说到一半"
    (v,) = versions(env, "c/2")
    assert (v["status"], v["error_code"], "answer" in v) == ("failed", "local_model", False)
    # 200 以后才报错的
    env.ctx.vision = Vision("http://x/v1", VISION_MODEL, transport=serving(lambda r: httpx.Response(200, content=b'data: {"error": {"message": "out of memory"}}\n\n')))
    with pytest.raises(ModelUnavailable) as e:
        list(env.ctx.vision.stream([{"type": "text", "text": "问"}], 10, {}, schema=gateway.LOCAL_SCHEMA))
    assert str(e.value) == "模型答到一半报错" and "out of memory" in e.value.answer       # 原文不进话里


# ───────────── 他本人的私事：发不发云端（sensitive.py） ─────────────

def habit(env, mid: str, line: str, hush: bool | None = False) -> None:
    """记一条习惯（values 填好了，看过没有别往外说的意思，hush=None 是还没看过），f 开头的编号是关于他的事。"""
    kind = FACT if mid.startswith("f") else HABIT
    rec = memory.new(kind, mid, line, None, [], {"by": "written"}, None, {"by": "file"}, ms("2026-12-01T09:00:00"),
                     hush=hush)
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        ledger.append(conn, env.ctx.blobs, SERVER, [rec], 1 << 20)


HEALTH = private({"降压药|血压药": "健康"})


class PrivacyReply:
    model = "simulator"
    url = None

    def __init__(self, status=False):
        self.status, self.calls = status, []

    def ask(self, content, *a, **k):
        text = content[0]["text"]
        self.calls.append(text)
        reply = nothing(text)
        if self.status:
            reply["1"] = ["身份和居留"]
        return reply, None, 0.0


NOTHING_SET = {k: {"send": None, "why": None, "wait": False} for k in sensitive.TOPICS}


@pytest.mark.parametrize("text,status", [
    ("我的 GWF 号是 <单号1>，在哪儿查进度？", True), ("GWF reference number\n<编号1>", True), ("UAN: <号码2>", True), ("BRP 卡丢了，卡号 <证件1>", True),
    ("学校给的 CAS 是 <编号1>", True), ("CoS 编号 <单号1>", True), ("IHS 付款单 <单号1>", True), ("eVisa 登录用 <账号1>", True),
    ("签证申请号 <单号1>", True), ("签证中心预约号:<单号1>", True), ("居留卡 <证件1> 到期", True), ("担保证明 <编号1>", True),
    ("the visa application reference <单号1>", True), ("DS-160 confirmation <编号1>", True), ("<单号1> 是我的 GWF 号", True),
    ("网页报错 Your GWF number does not match our records。我填的是 <编号1>,邮箱 <邮箱1>。", True), ("GWF 填的 <编号1>，GWF 号 <编号1> 不对", True), ("COS 编号 <单号1>", True),
    # 对照：本机 Agent 未判为他的身份和居留
    ("GWF 号是什么？在哪儿能查到？", False), ("什么是 eVisa？BRP 还用不用带？", False), ("GWF 号是什么？" + "在网上找了一圈也没看懂，" * 6 + "快递 <单号1> 到了没有？", False), ("UKVI 的客服电话 <电话1>", False), ("CAS 是谁发的，<公司1> 吗", False),
    ("Visa card <银行卡1>", False), ("cos 是余弦，<编号1>", False), ("COS 桶 <编号1>", False), ("快递单号 <单号1>", False), ("The visas <单号1>", False), ("移民律师的电话 <电话1>", False),
])
def test_visa_references_are_his_status(text, status):
    """保留原正反例。代号周围的语言由 Agent 判定，同一个身份决定必须触发相同的授权检查。"""
    local = PrivacyReply(status)
    items, _ = sensitive.classify(runtime.local(local), [{"content": "前几轮的 GWF <单号9>"}, {"content": text}], originals=[])
    assert len(local.calls) == 1 and "前几轮" not in local.calls[0]
    assert [x["topic"] for x in items] == (["status"] if status else [])
    assert all(x["his"] and x["what"] and x["what"] in " ".join(text.split()) for x in items)
    outcome = sensitive.decide(items, NOTHING_SET)
    assert (outcome["ask"], outcome["action"]) == ((["status"], "local") if status else ([], "cloud"))


@pytest.mark.parametrize("text", ["GWF 号 <编号1>", "<单号2> 是我的签证申请号", "签证申请号 " + "·" * 90 + "<单号1>"])
def test_visa_generic_codes_obey_the_same_structured_decision_at_any_distance(text):
    for status in (True, False):
        items, _ = sensitive.classify(runtime.local(PrivacyReply(status)), [{"content": text}], originals=[])
        assert [x["topic"] for x in items] == (["status"] if status else [])


@pytest.mark.parametrize("text, status, want", [
    ("我的 GWF012345678 到哪一步了", False, True), ("我的 share code W12 345 678 什么时候过期", False, True), ("分享码 SVY 3BF 7QX 还能用几天", False, True), ("IHS 编号 IHS123456789", False, True),
    ("签证申请号 3434-5678-9012-3456 查一下", True, True), ("BRP ZU1234567 丢了", False, True), ("my UAN is 3434567890123456", True, True), ("ＧＷＦ０１２３４５６７８ 到哪了", False, True),
    ("GWF 号是什么？在哪儿能查到？", False, False), ("快递 SF1234567890 到哪了", False, False), ("签证 2026-12-08 到期的规定是哪年出的", False, False), ("eVisa 是 2025 年开始的吗", False, False)])
def test_a_visa_number_is_seen_before_it_is_coded(text, status, want):
    """原文有固定凭据格式时即使模型漏判也要保护。纯数字已换成通用代号，其语义由结构决定给出。"""
    local = PrivacyReply(status)
    items, _ = sensitive.classify(runtime.local(local), [{"content": "我的 <编号1> 到哪一步了"}], originals=["查到的别的资料", text])
    assert len(local.calls) == 1 and text not in local.calls[0]
    assert [x["topic"] for x in items] == (["status"] if want else [])
    assert not re.search("[0-9]{3}", json.dumps(items, ensure_ascii=False))


@pytest.mark.parametrize("text", ["<证件1>", "＜证件２＞", "GWF012345678", "ＩＨＳ１２３４５６７８９", "W12 345 678", "SVY 3BF 7QX", "ZU1234567"])
def test_credential_evidence_survives_a_missed_agent_decision_without_nearby_words(text):
    items, _ = sensitive.classify(runtime.local(PrivacyReply()), [{"content": "<编号1>"}], originals=[text])
    assert sensitive.decide(items, NOTHING_SET)["ask"] == ["status"]
    assert text not in json.dumps(items, ensure_ascii=False)


@pytest.mark.parametrize("text", ["GWF012345678", "3434-5678-9012-3456", "ＩＨＳ１２３４５６７８９"])
def test_local_receipt_classification_keeps_the_agent_topic_without_copying_credentials(text):
    items, _ = sensitive.classify(runtime.local(PrivacyReply(True)), [{"content": text}], originals=[text])
    assert [x["topic"] for x in items] == ["status"]
    assert not re.search(r"\d", json.dumps(items, ensure_ascii=False))


@pytest.mark.parametrize("text", ["3434-5678-9012-3456", "3434567890123456"])
def test_ambiguous_credential_after_masking_does_not_force_a_topic(text):
    for status in (True, False):
        items, _ = sensitive.classify(runtime.local(PrivacyReply(status)), [{"content": "<编号1>"}], originals=[text])
        assert [x["topic"] for x in items] == (["status"] if status else [])


@pytest.mark.parametrize("text", [
    "GWF012345678", "ＧＷＦ０１２３４５６７８", "IHS-123456789", "W12 345 678", "SVY 3BF 7QX",
    "ZU1234567", "3434567890123456", "3434-5678-9012-3456", "1234 5678 9012 3456",
    "https://example.invalid/?q=GWF012345678",
])
def test_unmasked_credential_is_never_a_valid_outgoing_message(text):
    passthrough = SimpleNamespace(final_check=lambda raw, others: raw)
    with pytest.raises(gateway.Refused, match="凭据") as err:
        gateway.checked(passthrough, [{"content": text}, {"content": "<编号1>"}], [])
    assert text not in str(err.value)


@pytest.mark.parametrize("text", [
    "https://example.invalid/docs/2026-12-08?q=GWF", "2026-12-08 19:36:10", "GWF <单号1>", "IHS <编号1>",
    "W12 <编号1>", "<证件9>", "<银行卡1>", "快递 SF1234567890 到哪了",
])
def test_masked_credential_or_plain_date_is_allowed_past_the_technical_guard(text):
    passthrough = SimpleNamespace(final_check=lambda raw, others: raw)
    assert gateway.checked(passthrough, [{"content": text}], []) == [{"content": text}]


@pytest.mark.parametrize("where", ["问的话", "资料", "记着的事", "以前的一轮"])
def test_a_visa_number_keeps_the_turn_here(env, tmp_path, where):
    """编号写在哪一样里都认：问的话、挑出的资料、记着的事；以前一轮里的，那一轮不进历史。"""
    local, cloud = fakes(env, tmp_path)
    said, headers = "我的 GWF012345678 到哪一步了？", chat(env)
    local.prepare = {"materials": [said] if where == "资料" else [], "question": said if where == "问的话" else "到哪一步了？", "entities": []}
    if where == "记着的事":
        local.prepare["facts"] = ["f1"]
        habit(env, "f1", "签证的 GWF012345678 是 2026 年 12 月交的")
    if where == "以前的一轮":                      # 那时候没认出来，发了；记录里原文还在
        cloud.answers += [["审理中。"], ["好。"]]
        first = ask(env, headers, "到哪一步了？")[-1]
        ext_id = f"{first['conversation']}/1"
        gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, DEVICE)
        old = {k: v for k, v in versions(env, ext_id)[-1].items() if k != "device_id"}
        assert gw._write(ext_id, datetime.now().astimezone(), {**old, "question": said}, None, None)
        done = ask(env, headers, "现在几点？", first["conversation"])[-1]
        assert done["answered_by"] == "cloud" and done["outgoing"]["history"] == []
        return
    done = ask(env, headers, said if where == "问的话" else "到哪一步了？")[-1]
    assert (done["answered_by"], done["sensitive"]["ask"], cloud.bodies) == ("local", ["status"], [])


def test_credential_after_real_redaction_and_grant_can_go_once(env, tmp_path):
    local, cloud = fakes(env, tmp_path)
    grant(env, "status", True)
    raw = "GWF012345678"
    local.prepare = {"materials": [], "question": raw, "entities": []}
    cloud.answers.append(["处理中。"])
    done = ask(env, chat(env), raw)[-1]
    assert (done["answered_by"], done["sensitive"]["found"], len(cloud.bodies)) == ("cloud", ["status"], 1)
    assert raw not in json.dumps(cloud.bodies) and "012345678" not in json.dumps(cloud.bodies)


@pytest.mark.parametrize("resend", [False, True])
def test_credential_left_unmasked_blocks_send_even_with_a_grant(env, tmp_path, monkeypatch, resend):
    """在最后一次替换时模拟遗漏，验证首次提交和重答，错误及审计均不带残留原文。"""
    local, cloud = fakes(env, tmp_path)
    grant(env, "status", True)
    text = "我的降压药够吃吗？"
    local.prepare = {"materials": [], "question": text, "entities": []}
    headers = chat(env)
    if resend:
        local.sensitive = HEALTH
        done = ask(env, headers, text)[-1]
        assert done["answered_by"] == "local" and done["sensitive"]["ask"] == ["health"]
        conv = done["conversation"]
        why = clicked_once(env, conv)
    cloud.answers.append(["不应当送达。"])
    raw = "3434-5678-9012-3456"
    check = Pseudonymizer.final_check
    monkeypatch.setattr(Pseudonymizer, "final_check", lambda self, t, others: check(self, t, others) + " " + raw)
    if resend:
        gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, "dev_x")
        with pytest.raises(gateway.Refused, match="凭据"):
            gw.resend(conv, 1, why)
    else:
        done = ask(env, headers, text)[-1]
        conv = done["conversation"]
        assert done["answered_by"] == "local" and done["stay"] == "credential" and done["outgoing"] is None
        assert "凭据" in sensitive.STAY[done["stay"]]
    records = versions(env, f"{conv}/1")
    assert not cloud.bodies and all(not r["cloud_called"] and not r.get("outgoing") for r in records)
    assert raw not in json.dumps(records, ensure_ascii=False)
    if resend:
        assert records[-1]["resent"]["state"] == "failed" and "凭据" in records[-1]["resent"]["error"]
        assert records[-1]["answer"] == done["answer"]


def test_his_health_is_answered_here_until_he_says(env, tmp_path):
    """这一轮的问题和资料里有他本人的健康：没定过时不发云端，本地模型照真名、原始的资料答；要发的留在 held，下一轮的历史里没有它。"""
    env.w.upload([frame("2026-12-08T13:00:00", "微信", "张三", "张三：降压药在盈科资本楼下的药店买")])
    env.project()
    local, cloud = fakes(env, tmp_path)
    headers = chat(env)
    local.prepare = {"materials": ["张三说降压药在盈科资本楼下的药店买。"], "question": "我的降压药在哪买的？", "entities": []}
    local.sensitive, local.local = HEALTH, {"answer": "张三说在盈科资本楼下的药店买的。"}
    events = ask(env, headers, "我的降压药在哪买的？")
    assert [e["stage"] for e in events if e["type"] == "stage"] == ["search", "pseudonymize", "local"]
    done = events[-1]
    assert "".join(deltas(events)) == done["answer"] == "张三说在盈科资本楼下的药店买的。"
    assert done["answered_by"] == "local" and done["outgoing"] is None and cloud.bodies == []
    assert done["sensitive"]["found"] == ["health"] and done["sensitive"]["action"] == "local" and done["sensitive"]["ask"] == ["health"]
    # 本机答的提示词：他的原话、查到的原文（真名），没有代号
    seen, prompt = local.others
    assert "几类私事" in seen and "<人物1>" in seen and "张三" not in seen
    assert "这一轮只在他自己的电脑上答" in prompt and "我的降压药在哪买的？" in prompt and "张三：降压药在盈科资本楼下的药店买" in prompt
    assert "<人物" not in prompt and "不要说你建不了、改不了提醒" in prompt and "不许说“我会提醒你”" in prompt
    (v,) = versions(env, f"{done['conversation']}/1")
    assert (v["status"], v["cloud_called"], v["answered_by"], v["answer"]) == ("done", False, "local", done["answer"])
    assert "outgoing" not in v and "<人物1>说降压药在<公司1>楼下的药店买" in v["held"]["messages"][-1]["content"]
    assert "张三" not in json.dumps(v["held"], ensure_ascii=False) and v["prompts"]["local"] == gateway.LOCAL_VERSION
    assert v["sensitive"]["items"] == [{"what": x, "topic": "health", "his": True} for x in ("我的降压药在哪买的?", "<人物1>说降压药在<公司1>楼下的药店买")]
    # 下一轮没有私事：发云端，历史里没有本机答的那一轮
    local.prepare = {"materials": [], "question": "那家店几点关门？", "entities": []}
    cloud.answers.append(["九点。"])
    events = ask(env, headers, "那家店几点关门？", done["conversation"])
    assert events[-1]["answered_by"] == "cloud" and [m["role"] for m in cloud.bodies[0]["messages"]] == ["system", "user"]


def paired_device(conn):
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    conn.execute("INSERT INTO devices(device_id,name,platform,sign_pub) VALUES ('x','fixture','iOS',%s) ON CONFLICT DO NOTHING", (key,))


def clicked_once(env, conversation):
    # Use a new host record for every click, including retries. A made-up seq must never authorize dispatch.
    from local_helper.secretary import LEARN
    with env.pool.connection() as conn:
        paired_device(conn)
        now = ledger.now_ms()
        choice = dict(learn_id="x", point=decisions.CLOUD, conversation_id=conversation, turn=1, status="once",
                      topics=["health"], created_ms=now, answered=dict(device_id="x", t_ms=now))
        seq, = ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(LEARN, "x", choice, now)], 1 << 20)
        return dict(by="once", learn_id="x", topics=["health"], seq=seq)


def grant(env, topic: str, send: bool | None) -> None:
    """他在 App 里改的一类。"""
    with env.pool.connection() as conn, conn.transaction():
        paired_device(conn)
        consent.put(conn, env.ctx.blobs, 1 << 20, topic, send, {"by": "app", "device_id": "x"}, said="你在 App「发不发云端」里改的")


@pytest.mark.parametrize("sends, said, action, ask_", [
    ({"health": True}, {"血压药": "健康"}, "cloud", []),
    ({"health": False}, {"血压药": "健康"}, "local", []),
    ({"health": True}, {"血压药": "健康", "够吃": "钱"}, "local", ["money"]),
    ({"health": False}, {"血压药": "健康", "够吃": "钱"}, "local", []),     # 有一类不发：不问别的
    ({}, {}, "cloud", []),
    ({}, {"血压药": "健康"}, "local", ["health"]),
])
def test_his_grants_decide(env, tmp_path, sends, said, action, ask_):
    local, cloud = fakes(env, tmp_path)
    for k, send in sends.items():
        grant(env, k, send)
    local.prepare = {"materials": [], "question": "我的血压药够吃吗？", "entities": []}
    local.sensitive = private(said)
    cloud.answers.append(["够。"])
    done = ask(env, chat(env), "我的血压药够吃吗？")[-1]
    sens = done["sensitive"]
    assert (sens["action"], sens["ask"], done["answered_by"], len(cloud.bodies)) == (action, ask_, action, action == "cloud")
    if sends and "health" in sens["found"]:
        assert sens["rules"]["health"] == {"send": sends["health"], "why": "你在 App 里改的"}


@pytest.mark.parametrize("line,restriction", [
    pytest.param(text, result, id=text) for text, result in (
        ("健康的事可以发给云端（换代号）", LOCAL),
        ("健康信息不可以发给云端", decision("pause", ["health"])),
    )
])
def test_a_line_about_sending_opens_nothing_and_is_not_sent(env, tmp_path, line, restriction):
    """习惯里写着发不发云端的一句：说到健康照样先在本机答；没说到的照常发，这一句不在发出去的里。"""
    local, cloud = fakes(env, tmp_path)
    habit(env, "h1", line, hush=None)
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "x")
    local.hush = restriction
    memory.heed(gw.files, gw.assistant)
    assert len(local.hushed) == 1 and line in local.hushed[0]
    with env.pool.connection() as conn:
        assert memory.find(conn, "h1")["hush"] is True
    local.hush = ORDINARY
    local.prepare, local.sensitive = {"materials": [], "question": "我的血压药够吃吗？", "entities": []}, HEALTH
    assert ask(env, chat(env), "我的血压药够吃吗？")[-1]["sensitive"]["ask"] == ["health"] and cloud.bodies == []
    local.prepare = {"materials": [], "question": "现在几点？", "entities": []}
    cloud.answers.append(["三点。"])
    ask(env, chat(env), "现在几点？")
    assert "发给云端" not in cloud.bodies[0]["messages"][-1]["content"]


def test_resend_sends_what_was_held(env, tmp_path):
    """先只在本机答的一轮，他点了“发”：发给云端重答，写发之前、答完两版（都是 done），本机的回答留着；再来一次什么都不做。
    云端出错：回答还是本机的，记着出错的原因，held 留着，再点能再发。他只点了那一次，后面的历史里没有它。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": ["张三说降压药在药店买。"], "question": "我的降压药在哪买的？", "entities": []}
    local.sensitive = HEALTH
    done = ask(env, chat(env), "我的降压药在哪买的？")[-1]
    conv = done["conversation"]
    held = versions(env, f"{conv}/1")[0]["held"]
    gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, "dev_x")
    why = clicked_once(env, conv)
    cloud.answers.append(httpx.Response(500, text="boom"))
    with pytest.raises(Exception):
        gw.resend(conv, 1, why)
    failed = versions(env, f"{conv}/1")[-1]                  # 请求到了云端：记 cloud_called 和 outgoing，回答还是本机的
    assert failed["answer"] == "本机答的" and (failed["resent"]["state"], failed["resent"]["error_code"]) == ("failed", "cloud")
    assert failed["cloud_called"] and failed["outgoing"] == held == failed["held"]
    cloud.answers.append(["<人物1>说在药店买。"])
    gw.resend(conv, 1, why)
    assert len(cloud.bodies) == 1  # An old click cannot authorize a second network attempt.
    why = clicked_once(env, conv)
    gw.resend(conv, 1, why)
    vs = versions(env, f"{conv}/1")
    assert [(v["status"], v["cloud_called"], v.get("answered_by"), v.get("resent", {}).get("state")) for v in vs] == [
        ("done", False, "local", None), ("done", True, "local", "sending"), ("done", True, "local", "failed"), ("done", True, "local", "sending"),
        ("done", True, "cloud", "done")]
    last = vs[-1]
    assert cloud.bodies[-1]["messages"] == held["messages"] and last["outgoing"] == held and "held" not in last
    assert (last["answer"], last["local_answer"], last["resent"]["by"]) == ("张三说在药店买。", "本机答的", "once")
    gw.resend(conv, 1, why)
    assert len(versions(env, f"{conv}/1")) == len(vs) and len(cloud.bodies) == 2
    # 他没点的那一类（topics 里没有）：不发
    local.prepare = {"materials": [], "question": "我的降压药多少钱？", "entities": []}
    assert ask(env, chat(env), "我的降压药多少钱？", conv)[-1]["turn"] == 2
    gw.resend(conv, 2, {**why, "topics": ["money"]})
    assert versions(env, f"{conv}/2")[-1]["resent"]["state"] == "withdrawn" and len(cloud.bodies) == 2
    # 下一轮：只发过那一次的不进发云端的历史
    local.prepare = {"materials": [], "question": "那家药店几点关门？", "entities": []}
    cloud.answers.append(["九点。"])
    done = ask(env, chat(env), "那家药店几点关门？", conv)[-1]
    assert done["answered_by"] == "cloud" and [m["role"] for m in cloud.bodies[-1]["messages"]] == ["system", "user"]


def test_a_name_that_is_a_word_written_down_before_he_clicks_send(env, tmp_path):
    """留着没发的那一份里露着「Baker」，他看见了写进词典，再点“发”：和平常的词同形，这时没有本机模型可问，照样换掉。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": ["Baker 说降压药在药店买。", "输 pear5521 开柜子。"], "question": "我的降压药在哪买的？柜子密码是 pear5521", "entities": []}
    local.sensitive = HEALTH
    conv = ask(env, chat(env), "我的降压药在哪买的？")[-1]["conversation"]
    assert "Baker" in versions(env, f"{conv}/1")[0]["held"]["messages"][-1]["content"]
    (tmp_path / "词典.md").write_text(DICTIONARY.replace("- 张三 | 小张\n", "- 张三 | 小张\n- Nora Baker\n"))
    cloud.answers.append(["好的。"])
    Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, "dev_x").resend(
        conv, 1, clicked_once(env, conv))
    text = cloud.bodies[-1]["messages"][-1]["content"]
    last = versions(env, f"{conv}/1")[-1]
    assert not re.search("Baker|pear5521", text) and "<姓名1> 说降压药" in text
    assert last["scan"]["replaced"][-1] == {"value": "Baker", "code": "<姓名1>", "found": "Baker"}


# ───────────── 口述备忘里听着像词典里名字的写法（homophones.py） ─────────────

HEARD = ("杭一周", "老航")          # 转写把「杭一舟」「老杭」写成了这样


def memo_heard(env, tmp_path) -> tuple[FakeLocal, FakeCloud, int]:
    """词典里有「杭一舟 | 老杭」；一条转好了、认过没说别往外发的备忘（假的转写），里面是同音写法。返回（本地模型，云端，备忘的编号）。"""
    local, cloud = fakes(env, tmp_path)
    (tmp_path / "词典.md").write_text(DICTIONARY.replace("- 张三 | 小张\n", "- 张三 | 小张\n- 杭一舟 | 老杭\n"))
    rec, asr = memo(env, "h-1", "2026-12-01T09:03:00"), FakeAsr()
    asr.said[sha(rec)] = ["明天上午十点给杭一周打电话", "老航说周五把合同带来"]
    env.w.upload([rec])
    env.project()
    worker(env, asr).step()
    env.project()
    judged.memos(env)
    seq = env.scalar("SELECT record_seq FROM voice_transcripts")
    assert env.r.get(f"/v1/records/{seq}")["transcript"]["names"] == [
        {"heard": "杭一周", "name": "杭一舟"}, {"heard": "老航", "name": "老杭", "real": "杭一舟"}]
    return local, cloud, seq


def test_heard_names_in_a_memo_get_the_dictionary_code(env, tmp_path):
    """查到的备忘的文字里有同音写法：发出去时和词典里的名字同一个代号（本地模型把它列成别的实体也一样），换回是词典的写法；
    对照表、留底的 codes 里只有词典的写法。preview 一样。
    备忘彻底删了以后再问：本地模型拿不到它，发出去的没有它的任何内容，哪张表里都没有它的同音写法。"""
    local, cloud, seq = memo_heard(env, tmp_path)
    headers = chat(env)
    local.plan = {"keywords": ["杭一舟"], "from": None, "to": None}

    def compress(prompt: str) -> dict:          # 像本地模型：资料里有这条备忘，才写进挑出的资料、列成实体
        said = "杭一周" in prompt
        return {"materials": ["12 月 1 日 9 点口述：明天上午十点给杭一周打电话，老航说周五把合同带来。"] if said else [],
                "question": "我跟杭一舟约了什么？",
                "entities": [{"text": "杭一周", "type": "人物"}, {"text": "老航", "type": "人物"}] if said else []}
    local.prepare = compress
    cloud.answers.append(["<人物1>约你明天上午十点打电话。"])
    done = ask(env, headers, "我跟杭一舟约了什么？")[-1]
    assert "他的口述备忘｜杭一舟、老杭：明天上午十点给杭一周打电话 老航说" in local.prompts[-2]
    sent = cloud.bodies[0]["messages"][-1]["content"]
    assert sent == ("我跟<人物1>约了什么?\n\n查到的资料:\n"
                    "- 12 月 1 日 9 点口述:明天上午十点给<人物1>打电话,<人物1>说周五把合同带来。")
    assert not any(key(w) in key(json.dumps(cloud.bodies, ensure_ascii=False)) for w in HEARD)
    assert done["answer"] == "杭一舟约你明天上午十点打电话。" and done["caught"] == []
    t = env.r.get("/v1/gateway/turns", conversation=done["conversation"])["turns"][0]
    assert t["codes"] == [{"code": "<人物1>", "category": "人物", "value": "杭一舟", "turn": 1}]
    assert t["found"] == [{"kind": "voice.transcript", "seq": seq, "t": t["found"][0]["t"], "n": 1}]
    env.project()
    assert env.scalar("SELECT json_agg(json_build_array(code, value)) FROM gateway_codes") == [["<人物1>", "杭一舟"]]

    # local-helper preview：将要发出去的一样
    gw = Gateway(env.pool, env.ctx, None, env.http.app.state.settings, "preview", preview=True)
    assert gw.preview(None, "我跟杭一舟约了什么？")[0][-1]["content"] == sent

    # 彻底删掉这条备忘（连同引用过它的问答）；再问同样的问题
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(utc("2026-12-01T09:00:00"), utc("2026-12-01T10:00:00"),
                                                       source="iphone:voice", turns=True), by="测试", screenpipe=None)
    env.project()
    with env.pool.connection() as conn:
        erase.finish_files(conn, env.ctx.blobs)
    cloud.answers.append(["没查到。"])
    done = ask(env, headers, "我跟杭一舟约了什么？")[-1]
    assert "杭一周" not in local.prompts[-2] and "打电话" not in local.prompts[-2]
    assert cloud.bodies[1]["messages"][-1]["content"] == "我跟<人物1>约了什么?\n\n查到的资料:\n(没有)"
    env.project()
    assert anywhere(env, [*HEARD, "打电话", "合同"]) == {}
    assert env.scalar("SELECT json_agg(json_build_array(code, value)) FROM gateway_codes") == [["<人物1>", "杭一舟"]]
    assert [x["turn"] for x in env.r.get("/v1/gateway/turns")["turns"]] == [1]       # 删掉的那个对话不在了
    assert done["answer"] == "没查到。"


@pytest.mark.parametrize("stored", ["词典那时读不了", "照以前那本找的"])
def test_heard_names_are_looked_for_when_the_stored_ones_do_not_count(env, tmp_path, monkeypatch, stored):
    """转写表里没有同音写法（刚转完那一刻词典读不了）、存的是照以前那本词典找的（后台还没重算）：换代号的时候照这一本当场找，发出去的是代号。
    后台重算完，照存着的，不再当场找。"""
    local, cloud, seq = memo_heard(env, tmp_path)
    path = tmp_path / "词典.md"
    good = path.read_text()
    if stored == "照以前那本找的":
        path.write_text(good.replace("- 杭一舟 | 老杭\n", ""))
        worker(env, FakeAsr()).step()
        path.write_text(good)
        assert env.scalar("SELECT names_dict IS NOT NULL AND names = '[]' FROM voice_transcripts")
    else:
        with env.pool.connection() as conn:                                  # voice.py 读不了词典时就这样存
            conn.execute("UPDATE voice_transcripts SET names = NULL, names_dict = NULL")
    asked = []
    pairs = homophones.Names.pairs
    monkeypatch.setattr(homophones.Names, "pairs", lambda self, text: asked.append(text) or pairs(self, text))
    local.plan = {"keywords": ["合同"], "from": None, "to": None}
    local.prepare = {"materials": ["口述：明天上午十点给杭一周打电话，老航说周五把合同带来。"], "question": "合同谁带来？", "entities": []}
    cloud.answers += [["<人物1>。"], ["<人物1>。"]]
    want = "合同谁带来?\n\n查到的资料:\n- 口述:明天上午十点给<人物1>打电话,<人物1>说周五把合同带来。"
    assert ask(env, chat(env), "合同谁带来？")[-1]["answer"] == "杭一舟。" and cloud.bodies[0]["messages"][-1]["content"] == want
    assert len(asked) == 1
    worker(env, FakeAsr()).step()
    asked.clear()
    ask(env, chat(env), "合同谁带来？")
    assert cloud.bodies[1]["messages"][-1]["content"] == want and asked == []


def test_heard_names_in_an_hour_summary(env, tmp_path):
    """查到的是用到这条备忘的小时总结（备忘自己没查到），总结里留着同音写法：一样换成词典里那个名字的代号。"""
    local, cloud, seq = memo_heard(env, tmp_path)
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary,"
                     " blocks, entities, model, prompt, took_ms) VALUES ('iphone:voice', 'hour', %s, %s, '2026-12-01', 0, %s,"
                     " 'b', '口述：「明天上午十点给杭一周打电话」，老航周五带合同来。', '[]', '{杭一周,老航}', 'm', 'p', 0)",
                     (utc("2026-12-01T09:00:00"), utc("2026-12-01T10:00:00"), seq))
    local.plan = {"keywords": [], "from": "2026-12-01T09:30:00+00:00", "to": "2026-12-01T10:00:00+00:00"}
    local.prepare = {"materials": ["12 月 1 日 9 点口述：明天上午十点给杭一周打电话，老航周五带合同来。"],
                     "question": "杭一舟找我干什么？", "entities": []}
    cloud.answers.append(["<人物1>周五带合同来。"])
    done = ask(env, chat(env), "杭一舟找我干什么？")[-1]
    assert "这一小时的总结：口述：「明天上午十点给杭一周打电话」" in local.prompts[-2]
    assert cloud.bodies[0]["messages"][-1]["content"] == (
        "<人物1>找我干什么?\n\n查到的资料:\n- 12 月 1 日 9 点口述:明天上午十点给<人物1>打电话,<人物1>周五带合同来。")
    assert done["answer"] == "杭一舟周五带合同来。" and done["caught"] == []
    t = env.r.get("/v1/gateway/turns", conversation=done["conversation"])["turns"][0]
    assert [f["kind"] for f in t["found"]] == ["screen.hour"]
    assert [c["value"] for c in t["codes"]] == ["杭一舟"]


def test_second_look_keeps_what_has_codes_inside():
    """再看一遍列的里面夹着代号的留下（pseudonym.scan：地址、地点、号码整段换，名字换露着的那几截）；光是代号的、不在文字里的丢掉。"""
    text = "寄到 Oakfield House, <地址1>，找 Mrs <人物1>，单号 <单号1>"
    names = [("地址", "Oakfield House, <地址1>"), ("单号", "<单号1>"), ("人物", "Mrs <人物1>"), ("地址", "Flat 9, <地址1>"), ("人物", "Mrs")]
    keep, drop = check_scan({"names": [{"text": t, "type": k} for k, t in names]}, text)
    assert [x["text"] for x in keep] == ["Oakfield House, <地址1>", "Mrs <人物1>", "Mrs"] and len(drop) == 2


def test_second_look_tidies_what_it_lists():
    """再看一遍列的写法两头的符号、群名后面的人数去掉再对（夹着的代号不动）；一个人写着几个名字的，文里有哪个算哪个。"""
    text = "王芳说周五来，Fiona 也来；青栎发货群里说发了；寄到 Oakfield House, <地点1>"
    names = [("人物", "「王芳」"), ("人物", "王芳（Fiona）"), ("账号", "青栎发货群（6）"), ("地点", "Oakfield House, <地点1>"),
             ("人物", "Wojtek (王老五)")]
    keep, drop = check_scan({"names": [{"text": t, "type": k} for k, t in names]}, text)
    assert [x["text"] for x in keep] == ["王芳", "王芳", "Fiona", "青栎发货群", "Oakfield House, <地点1>"]
    assert [x["text"] for x in drop] == ["Wojtek (王老五)"]


def test_candidates_come_from_descriptions_and_turns(env, tmp_path):
    """等着判断的名字：屏幕描述里认出过 2 次以上的、问答里本地模型列过的（挑资料时、再看一遍时，1 次就算）、换代号时程序自己认出来的
    单位名（1 次就算）、「待确认」里程序写的；号码、人人都知道的、词典里有的、他亲手写进「待确认」的不要。"""
    local, cloud = fakes(env, tmp_path)
    local.prepare = {"materials": ["和周航在蓝湖诊所见面，电话 13812345678，孩子在启岚小学"], "question": "几点见周航？",
                     "entities": [{"text": "周航", "type": "人物"}, {"text": "13812345678", "type": "电话"},
                                  {"text": "朝阳", "type": "人物"}, {"text": "学号 3301", "type": "证件"}]}
    local.scan = {"names": [{"text": "蓝湖诊所", "type": "机构"}]}
    cloud.answers += [["好"], ["好"]]
    headers = chat(env)
    conv = ask(env, headers, "几点见周航？")[-1]["conversation"]
    local.scan = {"names": []}
    ask(env, headers, "几点见周航？", conv)
    for i, (day, ents) in enumerate([(8, ["张三", "Claude", "青石科技"]), (9, ["张三", "claude"]), (9, ["张三", "李四"]),
                                     (9, ["青石科技", "2026-12-09"]), (9, ["GitHub", "2026-12-09"]), (10, ["朝阳", "白鹭"]),
                                     (10, ["朝阳"]), (10, ["周航"])]):
        with env.pool.connection() as conn:
            conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, entities, model,"
                         " prompt, image_width, image_seqs, took_ms) VALUES ('mac:screen', %s, '{1}', %s, now(), %s,"
                         " 'm', 'p', 1920, '{}', 0)", (f"s{i}", f"2026-12-{day:02d}T12:00:00Z", ents))
    d = Dictionary([("人物", ["李四"])], keep=["白鹭"], pending=["王五", "蓝鲸计划"], counted=["王五"])
    with env.pool.connection() as conn:
        got = candidates(conn, d, "Europe/London")
    today = t_today()
    assert got == [{"name": "周航", "count": 3, "days": sorted({"2026-12-10", today})},
                   {"name": "张三", "count": 3, "days": ["2026-12-08", "2026-12-09"]},
                   {"name": "青石科技", "count": 2, "days": ["2026-12-08", "2026-12-09"]},
                   {"name": "启岚小学", "count": 1, "days": [today]},           # 没有模型列，程序认的单位名
                   {"name": "蓝湖诊所", "count": 1, "days": [today]},
                   {"name": "王五", "count": 0, "days": []}]


def t_today() -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/London")).date().isoformat()


def test_turn_in_flight_whose_earlier_turn_is_erased_with_turns(env, tmp_path):
    """8090 的问答（不经过入口，没有“这一句删了没有”可查）：这一轮在跑的时候，带 --turns 删掉了这个对话前面的一轮
    （它带着的历史里有那一轮）：这一轮不写，抛 Erased。"""
    from datetime import datetime, timezone

    from local_helper import erase
    from local_helper.gateway import Erased
    local, cloud = fakes(env, tmp_path)
    env.w.upload([note("n1", "暗号 天王盖地虎", "2026-12-01T08:00:00")])
    env.project()
    local.plan = {"keywords": ["天王盖地虎"], "from": None, "to": None}
    local.prepare = {"materials": ["暗号是天王盖地虎"], "question": "暗号是什么？", "entities": []}
    gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, DEVICE)
    cloud.answers.append(["记下了"])
    assert list(gw.ask("h", 1, "暗号是什么"))[-1]["type"] == "done"
    local.plan = {"keywords": [], "from": None, "to": None}            # 第 2 轮自己什么都没查到
    cloud.answers.append(["接着说"])
    run = gw.ask("h", 2, "接着说")
    assert next(run)["stage"] == "search" and next(run)["stage"] == "pseudonymize"
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(datetime(2026, 12, 1, 7, 59, tzinfo=timezone.utc),
                                                       datetime(2026, 12, 1, 8, 1, tzinfo=timezone.utc),
                                                       source="iphone:notes", turns=True), by="测试", screenpipe=None)
    with pytest.raises(Erased):
        list(run)
    assert versions(env, "h/2") == [] and len(cloud.bodies) == 1
