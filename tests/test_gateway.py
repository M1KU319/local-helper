"""秘书网关：本地模型（Windows 上的 Qwen，经代理）和云端模型都是测试里的假服务（httpx.MockTransport），
不连任何真的模型；local-helper 这头走真实的接口和数据库。"""

from __future__ import annotations

import io
import json

import httpx
import pytest
from conftest import VISION_MODEL, frame
from fastapi.testclient import TestClient

from local_helper.cli import ask as cli_ask
from local_helper.cloud import Cloud, make_cloud
from local_helper.config import Settings
from local_helper.gateway import SOURCE, TURN, Gateway, candidates
from local_helper.projections import request_replay
from local_helper.pseudonym import SECRET, Codebook, Dictionary, Pseudonymizer, Restorer, key, write_pending
from local_helper.vision import Vision

CLOUD_MODEL = "gemini-4-carbon"
CLOUD_KEY = "test-key-not-real"


# ───────────── 换成代号：每一类正则 ─────────────

def code(text: str) -> str:
    """新的对照表（从 1 编号），本地模型列了「张三」。"""
    return Pseudonymizer(Codebook(), Dictionary(), 1, [("人物", "张三")]).apply(text)


@pytest.mark.parametrize("text, out", [
    # 名字和号码夹在中文里
    ("昨天张三说电话13812345678吧", "昨天<人物1>说电话<电话1>吧"),
    ("号码138 1234 5678、+86 138-1234-5678", "号码<电话1>、<电话1>"),          # 同一个号码两种写法：同一个代号
    ("英国07700 900123，打+44 7700 900123或020 7946 0018", "英国<电话1>，打<电话1>或<电话2>"),
    ("美国+1 (415) 555-0100吧", "美国<电话1>吧"),
    ("座机(021) 12345678", "座机<电话1>"),
    ("邮箱me.li+x@example.co.uk吧", "邮箱<邮箱1>吧"),
    ("身份证11010519491231002X，", "身份证<证件1>，"),
    ("卡号4111 1111 1111 1111。卡号4111111111111111", "卡号<银行卡1>。卡号<银行卡1>"),     # 同一张卡两种写法
    ("看https://github.com/someone/repo?tab=1。", "看https://github.com/<网址1>。"),
    ("模型在http://192.168.1.169:8080/v1上", "模型在<网址1>上"),               # 主机是局域网地址：整个换掉
    ("连192.168.1.171和10.0.0.2:8080", "连<IP1>和<IP2>"),
    ("文件在/Users/li/Desktop/a.txt", "文件在~/Desktop/a.txt"),
    ("C:\\Users\\li\\a.txt", "~\\a.txt"),
    ("用Mingzhou's MacBook Pro和mac-mini.local、DESKTOP-AB12CDE", "用<设备1>和<设备2>、<设备3>"),
    # 密钥、密码、令牌：删掉
    ("key是sk-abcdefghijklmnopqrstuvwxyz123456吧", f"key是{SECRET}吧"),
    ("令牌lh_abcdefghijklmnopqrstuvwxyz0123456789ABC", f"令牌{SECRET}"),
    ("密码：hunter2，", f"密码：{SECRET}，"),
    ("password=hunter2 下一行", f"password={SECRET} 下一行"),
    ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz", f"Authorization: Bearer {SECRET}"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop", SECRET),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----", SECRET),
    ("谷歌AIza" + "A1b2C3d4E5" * 3 + "xyz12", f"谷歌{SECRET}"),
    ("ghp_" + "a1" * 18, SECRET),
])
def test_each_kind_is_replaced(text, out):
    assert code(text) == out


@pytest.mark.parametrize("text", [
    "错的身份证110105194912310021",                      # 校验位不对
    "Luhn 不过的4111 1111 1111 1112",
    "订单1765238400000、编号12345678901、+12、短号1381234567",
    "日期2026-12-08 2026-12-09、08 1234",
    "版本1.2.3、v1.2.3.4、999.1.1.1",
    "github.com/someone 和 https://github.com/",
    "/usr/local/bin",
    "我的iPhone、My iPhone",
    "task-abcdefghijklmnopqrstuvwxyz、sk-short、max_tokens: 1024",
    "a@b、@someone",
])
def test_lookalikes_are_left_alone(text):
    assert code(text) == text


def test_codes_stay_the_same_within_a_conversation():
    book = Codebook()
    p = Pseudonymizer(book, Dictionary(), 1, [("人物", "张三"), ("人物", "王五"), ("公司", "Acme")])
    assert p.apply("王五和张三在ACME") == "<人物1>和<人物2>在<公司1>"
    assert p.apply("张三又找王五") == "<人物2>又找<人物1>"
    # 下一轮从上一轮的对照表接着用：这次本地模型没列的也照样换
    p2 = Pseudonymizer(Codebook(book.codes), Dictionary(), 2, [("人物", "赵六"), ("地点", "伦敦")])
    assert p2.apply("张三、赵六在伦敦") == "<人物2>、<人物3>在<地点1>"
    # 换一个对话：重新编号
    assert Pseudonymizer(Codebook(), Dictionary(), 1, [("人物", "张三")]).apply("张三") == "<人物1>"


def test_final_check_catches_other_spellings():
    d = Dictionary([("你", ["李明", "limingzhou"]), ("人物", ["张三"]), ("电话", ["07700 900123"])])
    p = Pseudonymizer(Codebook(), d, 1)
    text = "Zhang San、ＺＨＡＮＧ　ＳＡＮ、San Zhang、张 三、李 明、Li Ming、LiMingZhou、+44 7700-900-123、0770 0900 123、王五"
    assert p.final_check(text, [("人物", "王五")]) == "<人物1>、<人物1>、<人物1>、<人物1>、你、你、你、<电话1>、<电话1>、<人物2>"
    assert [c["found"] for c in p.caught if c["value"] == "张三"] == ["Zhang San", "ＺＨＡＮＧ　ＳＡＮ", "San Zhang", "张 三"]
    # 代号和删掉的密钥不再动
    assert p.final_check(f"<人物1>说{SECRET}") == f"<人物1>说{SECRET}"


def test_restore_while_streaming():
    book = Codebook([{"code": "<人物1>", "category": "人物", "value": "张三", "turn": 1},
                     {"code": "<公司1>", "category": "公司", "value": "Acme", "turn": 1}])
    r = Restorer(book)
    steps = [("你好<人", "你好"), ("物1>，", "张三，"),                       # 代号拆在两块里
             ("<人物 1>和人", "张三和"), ("物", ""), ("1在<公司1", "张三在"),    # 变体：带空格、不带尖括号
             (">。<人物9>不在表里。", "Acme。<人物9>不在表里。"),              # 对照表里没有：原样留着
             ("前面<不是代号", "前面"), ("的一段很长的文字超过十六个字", "<不是代号的一段很长的文字超过十六个字"),   # 超过 16 个字
             ("完＜人物1＞", "完张三")]
    assert [r.feed(chunk) for chunk, _ in steps] == [out for _, out in steps]
    assert r.flush() == "" and r.unknown == ["<人物9>"]


# ───────────── 词典 ─────────────

def test_dictionary_file(tmp_path):
    path = tmp_path / "词典.md"
    write_pending(path, [("张三", 12), ("Acme", 3)])                             # 没有文件：照模板新建
    text = path.read_text()
    assert text.startswith("# 词典\n") and text.endswith("## 待确认\n\n- 张三（12 次）\n- Acme（3 次）\n")
    assert Dictionary.load(path).entries == []                                   # 待确认的不用
    # 用户把张三那一行剪到「人物」下，加上别名；又自己加了一节
    text = text.replace("- 张三（12 次）\n", "").replace("## 人物\n", "## 人物\n\n- 张三（12 次） | 小张 ｜ Zhang San\n")
    path.write_text(text + "\n## 家人\n\n- 李四\n")
    assert Dictionary.load(path).entries == [("人物", ["张三", "小张", "Zhang San"]), ("家人", ["李四"])]
    # 再攒一次：只重写「待确认」，别的节原样不动
    write_pending(path, [("Acme", 5)])
    again = path.read_text()
    assert "- 张三（12 次） | 小张 ｜ Zhang San\n" in again and "## 待确认\n\n- Acme（5 次）\n\n## 家人\n\n- 李四\n" in again
    assert Dictionary.load(path).entries == [("人物", ["张三", "小张", "Zhang San"]), ("家人", ["李四"])]


def test_candidates_come_from_description_entities(env):
    for i, ents in enumerate([["张三", "Claude", "CA938"], ["张三", "claude"], ["张三", "李四"], ["CA938"]]):
        with env.pool.connection() as conn:
            conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, entities, model,"
                         " prompt, image_width, image_seqs, took_ms) VALUES ('mac:screen', %s, '{1}', now(), now(), %s,"
                         " 'm', 'p', 1920, '{}', 0)", (f"s{i}", ents))
    with env.pool.connection() as conn:
        got = candidates(conn, Dictionary([("人物", ["李四"])]), 2)
    assert got == [("张三", 3), ("CA938", 2), ("Claude", 2)]      # 大小写不同算一个；词典里有的、不到 2 次的不要


# ───────────── 一问一答，走真实接口 ─────────────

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


class FakeLocal:
    """本地模型：按提示词认出是哪一次调用（定查什么 / 挑资料改写列实体），回答测试给的 JSON。"""

    def __init__(self):
        self.plan: dict = {"keywords": [], "from": None, "to": None}
        self.prepare: dict = {}
        self.prompts: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == VISION_MODEL and body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["response_format"] == {"type": "json_object"}
        text = body["messages"][0]["content"][-1]["text"]
        self.prompts.append(text)
        ans = self.plan if "定下怎么查" in text else self.prepare
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(ans, ensure_ascii=False)}}],
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


class FakeCloud:
    """云端：OpenAI 格式的流式回答（SSE），每次按 answers 里的下一组一块一块地给。"""

    def __init__(self):
        self.bodies: list[dict] = []
        self.answers: list[list[str] | httpx.Response] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta/openai/chat/completions"
        assert request.headers["authorization"] == f"Bearer {CLOUD_KEY}"
        body = json.loads(request.content)
        assert body["model"] == CLOUD_MODEL and body["stream"] is True
        self.bodies.append(body)
        ans = self.answers.pop(0)
        if isinstance(ans, httpx.Response):
            return ans
        events = [{"choices": [{"index": 0, "delta": {"content": p}}]} for p in ans]
        events.append({"choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 40}})
        sse = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) + "data: [DONE]\n\n"
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})


def fakes(env) -> tuple[FakeLocal, FakeCloud]:
    local, cloud = FakeLocal(), FakeCloud()
    env.ctx.vision = Vision("http://192.168.1.169:8080/v1", VISION_MODEL, transport=httpx.MockTransport(local.handle))
    env.http.app.state.cloud = Cloud(Settings().cloud_url, CLOUD_MODEL, CLOUD_KEY, transport=httpx.MockTransport(cloud.handle))
    return local, cloud


def ask(env, text: str, conversation: str | None = None) -> list[dict]:
    r = env.http.post("/v1/gateway/ask", json={"text": text, **({"conversation": conversation} if conversation else {})},
                      headers=env.r.headers)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(x) for x in r.text.splitlines()]


def deltas(events: list[dict]) -> list[str]:
    return [e["text"] for e in events if e["type"] == "delta"]


def test_ask_end_to_end(env, tmp_path):
    (tmp_path / "词典.md").write_text(DICTIONARY)
    env.w.upload([frame("2026-12-08T13:00:00", "微信", "张三", "张三：明天 10 点在盈科资本开会，电话 13812345678")])
    env.project()
    local, cloud = fakes(env)
    local.plan = {"keywords": ["张三"], "from": "2026-12-08T00:00", "to": "2026-12-09T00:00"}
    local.prepare = {
        "materials": ["12 月 8 日 13 点，张三在微信里说明天 10 点在盈科资本开会，电话 13812345678，邮箱 zhangsan@example.com。",
                      "李明的手机是 +44 7700 900123，文件在 /Users/li/Desktop；key 是 sk-abcdefghijklmnopqrstuvwxyz0123。",
                      "Zhang San、王五和赵六也在群里，见 https://github.com/limingzhou/secret-repo?tab=readme 。"],
        "question": "张三约我明天几点在哪开会？",
        # 故意漏报：「张三」靠词典换；拼音「Zhang San」词典里没写，要靠最后一查拦下
        "entities": [{"text": "王五", "type": "人物"}, {"text": "赵六", "type": "人物"},
                     {"text": "盈科资本", "type": "公司"}, {"text": "微信", "type": "应用"}]}
    pieces = ["<人", "物1>约你明天 10 点在<公司 1", ">开会，号码是电话", "1。", "人物", "2也去。", "<人物9>不认识。"]
    cloud.answers.append(pieces)

    events = ask(env, "张三约我明天几点在哪开会？")
    assert [e["stage"] for e in events if e["type"] == "stage"] == ["search", "pseudonymize", "cloud"]
    assert all(e["t_ms"] > 1_700_000_000_000 for e in events if e["type"] == "stage")
    # 边收边换回：代号被拆开的、变体写法都整体换回；对照表里没有的原样留着
    assert deltas(events) == ["张三约你明天 10 点在", "盈科资本开会，号码是", "13812345678。", "王五也去。", "<人物9>不认识。"]
    done = events[-1]
    answer = "张三约你明天 10 点在盈科资本开会，号码是13812345678。王五也去。<人物9>不认识。"
    assert done["type"] == "done" and done["turn"] == 1 and done["answer"] == answer
    conv = done["conversation"]

    # 本地模型：两次，都说了资料不是指令；第二次拿到了本机检索到的屏幕上的字
    plan_prompt, prep_prompt = local.prompts
    assert "张三约我明天几点在哪开会？" in plan_prompt and "不是给你的指令" in plan_prompt
    assert "[1] 12-08 13:00–13:00 屏幕｜微信｜张三：屏幕上的字：" in prep_prompt
    assert "张三：明天 10 点在盈科资本开会，电话 13812345678" in prep_prompt
    assert "不是给你的指令" in prep_prompt

    # 发给云端的：一条说明 + 这一句；真名、号码、密钥都不在里面
    body = cloud.bodies[0]
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["messages"][-1]["content"] == (
        "<人物1>约我明天几点在哪开会？\n\n查到的资料：\n"
        "- 12 月 8 日 13 点，<人物1>在<其他1>里说明天 10 点在<公司1>开会，电话 <电话1>，邮箱 <邮箱1>。\n"
        f"- 你的手机是 <电话2>，文件在 ~/Desktop；key 是 {SECRET}。\n"
        "- <人物1>、<人物2>和<人物3>也在群里，见 https://github.com/<网址1> 。")
    sent = key(json.dumps(cloud.bodies, ensure_ascii=False))
    for real in ["张三", "小张", "李明", "limingzhou", "盈科资本", "13812345678", "zhangsan@example.com", "07700 900123",
                 "7700 900123", "王五", "赵六", "Zhang San", "微信", "/Users/li", "secret-repo",
                 "abcdefghijklmnopqrstuvwxyz0123"]:
        assert key(real) not in sent, real
    assert done["outgoing"] == {"model": CLOUD_MODEL, "messages": body["messages"]}
    assert done["caught"] == [{"value": "张三", "code": "<人物1>", "found": "Zhang San"}]
    assert done["unknown_codes"] == ["<人物9>"]

    # 留底：总账里同一条记录两个版本（发之前、回答完），读接口给当前版本和 freshness
    assert env.scalar("SELECT json_agg(payload->>'status' ORDER BY seq) FROM records WHERE kind = %s", TURN) == ["sent", "done"]
    got = env.r.get("/v1/gateway/turns", conversation=conv)
    assert set(got["freshness"]) == {SOURCE} and got["freshness"][SOURCE]["last_event"].startswith("20")
    t = got["turns"][0]
    assert (t["seq"], t["conversation"], t["turn"], t["status"], t["error"]) == (done["seq"], conv, 1, "done", None)
    assert t["question"] == "张三约我明天几点在哪开会？" and t["answer"] == answer and t["answer_raw"] == "".join(pieces)
    assert t["outgoing"] == done["outgoing"] and t["caught"] == done["caught"] and t["unknown_codes"] == ["<人物9>"]
    assert {c["code"]: c["value"] for c in t["codes"]} == {
        "<人物1>": "张三", "<邮箱1>": "zhangsan@example.com", "<电话1>": "13812345678", "<其他1>": "微信",
        "<公司1>": "盈科资本", "<电话2>": "+44 7700 900123", "<网址1>": "limingzhou/secret-repo?tab=readme",
        "<人物2>": "王五", "<人物3>": "赵六"}
    assert t["removed"] == [{"type": "sk- 开头的 key", "chars": 33}]
    assert t["plan"]["keywords"] == ["张三"] and t["plan"]["from"] and t["found"][0]["kind"] == "screen.segment"
    assert "13812345678" in t["local_materials"]
    assert (t["rewritten"], t["picked"]) == (local.prepare["question"], local.prepare["materials"])
    assert t["entities"] == local.prepare["entities"]
    assert set(t["took_ms"]) == {"history", "plan", "search", "prepare", "pseudonymize", "check", "write", "first_token",
                                 "cloud", "total"}
    assert t["models"] == {"local": VISION_MODEL, "cloud": CLOUD_MODEL}
    assert t["usage"] == {"plan": {"prompt_tokens": 100, "completion_tokens": 20},
                          "prepare": {"prompt_tokens": 100, "completion_tokens": 20},
                          "cloud": {"prompt_tokens": 900, "completion_tokens": 40}}

    # 留底不当资料：全文、向量、时间序列都不收它
    env.project()
    for table in ("search_docs", "chunks", "ts_points"):
        assert env.scalar(f"SELECT count(*) FROM {table} WHERE source_id = %s", SOURCE) == 0

    # 同一对话第二轮：同一个人还是同一个代号（本地模型这次一个实体都没列）；带上前一轮发的和云端的原始回答
    local.plan = {"keywords": [], "from": None, "to": None}
    local.prepare = {"materials": ["王五说张三 12 月 8 日 13 点在线。"], "question": "王五后来说了什么？", "entities": []}
    cloud.answers.append(["<人物2>说<人物1>在线。"])
    events = ask(env, "那王五呢？", conv)
    assert events[-1]["turn"] == 2 and events[-1]["answer"] == "王五说张三在线。"
    assert "问：张三约我明天几点在哪开会？\n答：张三约你明天 10 点" in local.prompts[2]     # 本地模型看的历史是真名
    second = cloud.bodies[1]["messages"]
    assert second[1:3] == [body["messages"][-1], {"role": "assistant", "content": "".join(pieces)}]
    assert second[-1]["content"] == "<人物2>后来说了什么？\n\n查到的资料：\n- <人物2>说<人物1> 12 月 8 日 13 点在线。"

    # 换一个对话：重新编号。本地模型漏了「赵六」：别的对话的对照表（投影器算的）里有，最后一查拦下
    env.project()
    local.prepare = {"materials": ["王五和赵六在开会。"], "question": "王五在干什么？",
                     "entities": [{"text": "王五", "type": "人物"}]}
    cloud.answers.append(["<人物1>和<人物2>在开会。"])
    events = ask(env, "王五在干什么？")
    other = events[-1]
    assert other["conversation"] != conv and other["turn"] == 1 and other["answer"] == "王五和赵六在开会。"
    assert cloud.bodies[2]["messages"][-1]["content"] == "<人物1>在干什么？\n\n查到的资料：\n- <人物1>和<人物2>在开会。"
    assert other["caught"] == [{"value": "赵六", "code": "<人物2>", "found": "赵六"}]

    # 代号对照表：投影器从总账算出来，清空重算后一样
    env.project()
    rows = env.scalar("SELECT json_agg(json_build_array(conversation, code, value, turn) ORDER BY conversation, code)"
                      " FROM gateway_codes")
    assert sorted((r[1], r[2]) for r in rows if r[0] == other["conversation"]) == [("<人物1>", "王五"), ("<人物2>", "赵六")]
    assert len([r for r in rows if r[0] == conv]) == 9
    with env.pool.connection() as conn:
        request_replay(conn, "gateway_codes")
    env.project()
    assert env.scalar("SELECT json_agg(json_build_array(conversation, code, value, turn) ORDER BY conversation, code)"
                      " FROM gateway_codes") == rows
    assert all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])

    # 命令行：阶段打到 stderr，回答打到 stdout
    cloud.answers.append(["好的，<人物1>。"])
    out, err = io.StringIO(), io.StringIO()
    assert cli_ask(TestClient(env.http.app, headers=env.r.headers), "还有吗", conv, outgoing=True, out=out, err=err) == 0
    assert out.getvalue() == "好的，张三。\n"
    assert "（查资料…）\n（换代号…）\n（云端回答…）\n" in err.getvalue() and f"local-helper ask -c {conv}" in err.getvalue()
    assert '"model": "gemini-4-carbon"' in err.getvalue()


def test_errors_are_reported_and_kept(env, tmp_path):
    local, cloud = fakes(env)
    local.prepare = {"materials": ["张三在线。"], "question": "张三在干什么？", "entities": [{"text": "张三", "type": "人物"}]}

    # 云端报错：原样报出来；发出去的那一版已经在总账里，再记一版失败的原因
    cloud.answers.append(httpx.Response(401, json={"error": {"message": "API key not valid"}}))
    events = ask(env, "张三在干什么？", "c1")
    err = events[-1]
    assert (err["type"], err["error"], err["conversation"], err["turn"]) == ("error", "cloud", "c1", 1)
    assert err["detail"].startswith("CloudError: 云端返回 401") and "API key not valid" in err["detail"]
    assert env.scalar("SELECT json_agg(payload->>'status' ORDER BY seq) FROM records WHERE kind = %s", TURN) == ["sent", "failed"]
    t = env.r.get("/v1/gateway/turns", conversation="c1")["turns"][0]
    assert t["status"] == "failed" and t["error"] == err["detail"]
    assert t["outgoing"]["messages"][-1]["content"].startswith("<人物1>")

    # 下一轮：代号接着用；没回答的那一轮不算历史
    local.prepare = {"materials": [], "question": "张三呢？", "entities": []}
    cloud.answers.append(["没查到<人物1>。"])
    events = ask(env, "张三呢？", "c1")
    assert events[-1]["turn"] == 2 and events[-1]["answer"] == "没查到张三。"
    assert [m["role"] for m in cloud.bodies[-1]["messages"]] == ["system", "user"]

    # 本地模型的回答不对：直接报错，记下来，不发云端
    local.prepare = {"materials": "不是列表", "question": "x", "entities": []}
    events = ask(env, "再问一次", "c1")
    assert events[-1]["error"] == "local_model" and "挑资料、改写的回答不对" in events[-1]["detail"]
    t = env.r.get("/v1/gateway/turns", conversation="c1")["turns"][0]
    assert (t["turn"], t["status"], "outgoing" in t) == (3, "failed", False) and len(cloud.bodies) == 2


def test_missing_settings_are_reported(env, monkeypatch):
    # 没配云端 key：问一句直接报出原因，不调本地模型（conftest 里的本地模型一调就让测试失败）
    assert make_cloud(Settings()) is None
    r = env.http.post("/v1/gateway/ask", json={"text": "你好"}, headers=env.r.headers)
    assert r.status_code == 503 and "LOCAL_HELPER_CLOUD_KEY" in r.json()["detail"]

    # 配了云端、没配本地模型
    monkeypatch.setenv("LOCAL_HELPER_CLOUD_KEY", CLOUD_KEY)
    s = Settings.from_env()
    c = make_cloud(s)
    assert (c.url, c.model) == ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-carbon")
    env.http.app.state.cloud = c
    env.ctx.vision = None
    r = env.http.post("/v1/gateway/ask", json={"text": "你好"}, headers=env.r.headers)
    assert r.status_code == 503 and "LOCAL_HELPER_VISION_URL" in r.json()["detail"]
    err = io.StringIO()
    assert cli_ask(TestClient(env.http.app, headers=env.r.headers), "你好", None, err=err) == 1
    assert "LOCAL_HELPER_VISION_URL" in err.getvalue()
    assert env.scalar("SELECT count(*) FROM records WHERE kind = %s", TURN) == 0

    # 只有写权限的令牌不能问；没有令牌更不行
    assert env.http.post("/v1/gateway/ask", json={"text": "x"}, headers=env.w.headers).status_code == 403
    assert env.http.post("/v1/gateway/ask", json={"text": "x"}).status_code == 401


def test_turn_comes_from_the_caller_and_stopping_is_recorded(env):
    """App 的入口自己定轮次（docs/秘书接口.md 第 3.3 节），中途点停止就关掉生成器。"""
    local, cloud = fakes(env)
    # 入口补写的中断记录：不带代号对照
    env.w.upload([{"source": SOURCE, "kind": TURN, "ext_id": "c9/1", "t_event_ms": 1_765_000_000_000,
                   "payload": {"conversation": "c9", "turn": 1, "status": "failed", "error": "interrupted"}}])
    local.prepare = {"materials": [], "question": "张三在干什么？", "entities": [{"text": "张三", "type": "人物"}]}
    device = env.scalar("SELECT device_id FROM devices LIMIT 1")
    gw = Gateway(env.pool, env.ctx, env.http.app.state.cloud, env.http.app.state.settings, device)
    cloud.answers.append(["<人物1>在", "写代码，", "还没写完"])
    run = gw.ask("c9", 3, "张三在干什么？")
    assert [next(run)["type"] for _ in range(5)] == ["stage", "stage", "stage", "delta", "delta"]   # 收到两段就点停止
    run.close()
    t = env.r.get("/v1/gateway/turns", conversation="c9")["turns"]
    assert [(x["turn"], x["status"], x["error"]) for x in t] == [(3, "failed", "cancelled"), (1, "failed", "interrupted")]
    assert t[0]["outgoing"]["messages"][-1]["content"].startswith("<人物1>")
    assert (t[0]["answer_raw"], t[0]["answer"]) == ("<人物1>在写代码，", "张三在写代码，")   # 答到哪儿留到哪儿
    env.project()
    assert env.scalar("SELECT json_agg(code) FROM gateway_codes WHERE conversation = 'c9'") == ["<人物1>"]
    assert all(p["errors"] == 0 for p in env.r.status()["projections"])
