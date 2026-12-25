"""办的一件事从关卡到总账、到秘书后台、到 App 的接口、再到删掉：真的关卡（errand/gate.py 当钩子跑）、真的收件接口、真的入口、
真的数据库；本地模型是假的，浏览器这一头按 browser.mjs 写的 state.json 喂。数据全是编的。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from late import everywhere
from test_errand import ERRAND, POST, SITE, Model, Run, T, fake_model, grounds
from test_errand_check import REPORT, THE_ONE, told_done
from test_secretary import REMEMBER, Lh

from local_helper import erase, sensitive
from local_helper.projections import errand as work
from local_helper.projections.registry import REGISTRY
from local_helper.secretary import decisions, errands, learn, memory, remember
from local_helper.secretary.names import tend

RUN = "2026-12-20-153012"
SAID = f"帮我填 https://{SITE}/apply 这张签证表，2027-03-01 出发"
FIX = "职业写错了，我是会计。我妈叫陈桂芳，紧急联系人填她"
C = "checkbox"
DONE = "提交成功\n申请号：VN20270301A\n请于 2027 年 2 月 20 日前递交护照"


@pytest.fixture()
def ledger(env, monkeypatch):
    """关卡往这儿记：原样转给测试里的收件接口（真的校验、真的总账）。down：收件接口停着。"""
    class Pipe(BaseHTTPRequestHandler):
        down = False

        def do_PUT(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            r = None if Pipe.down else env.http.request("PUT", self.path, content=body, headers={k: v for k, v in self.headers.items() if k.lower() != "host"})
            out = r.content if r else b"{}"
            self.send_response(r.status_code if r else 503)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self) -> None:
            r = env.http.request("GET", self.path, headers={"Authorization": self.headers["Authorization"]})
            self.send_response(r.status_code)
            self.send_header("Content-Length", str(len(r.content)))
            self.end_headers()
            self.wfile.write(r.content)

        def log_message(self, *a) -> None:
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Pipe)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LOCAL_HELPER_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LOCAL_HELPER_TOKEN", env.w.headers["Authorization"].removeprefix("Bearer "))
    monkeypatch.setenv("LOCAL_HELPER_READ_TOKEN", env.r.headers["Authorization"].removeprefix("Bearer "))
    monkeypatch.setenv("ERRAND_MODEL", "编的模型")
    model = fake_model(monkeypatch)
    yield Pipe
    server.shutdown()
    model.shutdown()


@pytest.fixture()
def lh(env, tmp_path, ledger):
    h = Lh(env, tmp_path)
    h.local.answers[REMEMBER] = lambda p: {"items": [
        {"type": "fact", "line": "妈妈叫陈桂芳", "section": "家人和朋友", "values": [{"value": "陈桂芳", "type": "人物"}], "same": None, "replaces": None, "rule": None}]
        if "我妈叫陈桂芳" in p.split("他这次说的")[1].split(">>>")[0] else []}
    yield h
    h.stop()


def at(run: Run, page: str, **state) -> None:
    run.state |= {"page": page, "title": "签证申请", **state}
    run.items.clear()


def press(run: Run, ref: str, text: str = "好", **got) -> tuple[str, str]:
    """关卡放行、他点了头的一下，真的按了：工具往 did.jsonl 写结果（browser.mjs），关卡接着记。回关卡说的。"""
    say = run.pre("click", {"ref": ref})
    assert say[0] != "deny", say
    with (run.d / "did.jsonl").open("a") as f:
        f.write(json.dumps({"pass": run.given.get("pass"), "changed": True, "download": None, **got}) + "\n")
    run.post("mcp__errand__click", {"ref": ref}, f"t{run.n}", text)
    return say


def do_it(lh: Lh, *, close: bool = True, pay: bool = False) -> Run:
    """几页的假表单：有猜的、推的，声明自己勾上；中途他改了一格、说了一句关于自己的事；交上去不问，看到确认页，这一轮末尾判办完了没有。
    pay：多一页付申请费，停下来问：第一次他没点头，说了那句，改好再问，他点了头。"""
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID).facts()
    at(run, "基本信息", text=run.state["text"] + "\n第 1 步，共 3 步")
    run.pre("open", {"url": f"https://{SITE}/apply"})
    run.post("mcp__errand__open", {"url": f"https://{SITE}/apply"}, f"t{run.n}")
    run.put("e1", T, "姓").put("e2", T, "职业").put("e3", "button", "下一步", form=POST).put("e4", T, "称谓")
    run.filled("e1", "ZHANG", "about_me", "f1")
    run.filled("e4", "Mr", "guess", "f2 写着男")
    run.filled("e2", "学生", "guess", "没写，按年纪猜的")
    press(run, "e3")
    at(run, "行程")
    run.put("e1", T, "入境日期").put("e2", T, "停留天数").put("e3", T, "住处").put("e4", C, "我声明以上内容属实")
    run.filled("e1", "2027-03-01", "said", "2027-03-01 出发")
    run.filled("e2", "30", "page", "本次最多停留 30 天")
    run.filled("e3", "酒店", "guess", "没说住哪，游客多半住酒店")
    run.filled("e4", "勾上", "guess", "必填")                                                       # 声明：自己勾上
    if pay:
        at(run, "付款", text="签证申请费 ¥680")
        run.put("e1", "button", "支付 ¥680", form=POST)
        Model.press = {"pays": "now", "amount": "¥680"}
        say = run.pre("click", {"ref": "e1"})
        assert say[0] == "ask", say
    run.hook("UserPromptSubmit", prompt=FIX, submitted_prompt=FIX, prompt_id="s########1")
    at(run, "基本信息")
    run.put("e2", T, "职业").put("e5", T, "紧急联系人")
    run.filled("e2", "会计", "said", "我是会计")
    run.filled("e5", "陈桂芳", "said", "我妈叫陈桂芳")
    if pay:
        at(run, "付款", text="签证申请费 ¥680")
        run.put("e1", "button", "支付 ¥680", form=POST)
        assert press(run, "e1")[0] == "ask"
        Model.press = {}
    at(run, "提交", text="已付款，请提交")
    run.put("e1", "button", "提交申请", form=POST)
    run.pre("click", {"ref": "e1"})                                                                # 不问，交上了
    with (run.d / "did.jsonl").open("a") as f:
        f.write(json.dumps({"pass": run.given.get("pass"), "changed": True, "download": None}) + "\n")
    at(run, "提交成功", text=DONE)
    run.post("mcp__errand__click", {"ref": "e1"}, f"t{run.n}", f"做了：点了「提交申请」。现在的页面：\n网址：https://{SITE}/done\n标题：签证申请\n{DONE}")
    if close:
        run.finish()
        run.hook("SessionEnd", reason="prompt_input_exit")
    return run


def rows(lh: Lh, kind: str) -> list[dict]:
    with lh.env.pool.connection() as conn:
        return conn.execute("SELECT seq, ext_id, t_event, payload FROM records WHERE kind = %s AND erased_by IS NULL ORDER BY seq", (kind,)).fetchall()


def read_all(lh: Lh) -> None:
    """秘书后台读到没有等着的为止。"""
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records r WHERE source_id = 'mac:errand' AND erased_by IS NULL AND (kind = 'errand.said'"
                              " OR payload->>'state' IN ('done', 'refused') AND (payload->>'do' = 'fill' OR payload->>'why' IS NOT NULL))"
                              " AND NOT EXISTS (SELECT 1 FROM errand_seen s WHERE s.record_seq = r.seq)") == 0)


def test_what_the_page_made_of_a_value_is_in_the_decision(lh):
    """网页把填的截短了：决定里写网站上现在的值，说明打进去的是什么。"""
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, f"填 https://{SITE}/ ，护照号码 EA1234567").put("e1", T, "护照号码")
    assert run.pre("fill", {"ref": "e1", "value": "EA1234567", "basis": "said", "source": "护照号码 EA1234567"})[0] == "allow"
    call = {"ref": "e1", "value": "EA1234567", "basis": "said", "source": "护照号码 EA1234567"}
    run.state["filled"].append({"id": f"t{run.n}", "key": "k", "page": run.state["page"], "url": run.state["url"], "group": "", "label": "护照号码", "value": "EA123456", "was": "", "read": "EA123456", "call": call, "t": time.time() * 1000})
    run.post("mcp__errand__fill", call, f"t{run.n}", "「护照号码」现在是「EA123456」（网页把「EA1234567」改成了这样）")
    read_all(lh)
    [d] = [r["payload"] for r in rows(lh, "chat.decision")]
    assert (d["chose"], d["detail"]["value"], d["detail"]["typed"]) == ("「护照号码」填「EA123456」", "EA123456", "EA1234567") and d["why"].endswith("；填的是「EA1234567」，网页改成了这样")


def worked_out(text: str) -> dict:
    """假的本机模型：Mr、Dr 是从他的话里推得出来的，停留 30 天是网页上写的，别的照平常答。"""
    m = re.search(r"^要填的：(Mr|Dr|30)$", text, re.M)
    return grounds(text, fits="yes", whose="用户", quote={"Mr": "生日 1991 年 7 月 23 日，男，中国国籍", "Dr": "称谓用博士", "30": "本次最多停留 30 天"}[m[1]]) if m else Model.plain(text)


def test_one_errand_from_the_gate_to_the_app(lh):
    Model.answer = lambda t: told_done(t) if REPORT in t or THE_ONE in t else worked_out(t)                       # 确认页那一句：本机模型也说成了
    run = do_it(lh, close=False, pay=True)
    read_all(lh)

    # 记下的事：写进 noted.txt（状态行和这一轮末尾显示），这一轮末尾说一遍
    assert (run.d / "noted.txt").read_text() == "记下了：妈妈叫陈桂芳（关于你）\n"
    say = run.finish()["systemMessage"]
    assert say.startswith("办完了") and say.endswith("\n这一轮记下了 1 条：妈妈叫陈桂芳（关于你）")
    [fact] = rows(lh, "chat.fact")
    assert (fact["payload"]["origin"]["errand"], fact["payload"]["said_in"]) == ({"id": RUN, "step": f"{RUN}/s2"}, None)
    assert "妈妈叫陈桂芳" in (lh.tmp / "关于我.md").read_text()
    run.hook("SessionEnd", reason="prompt_input_exit")
    assert not run.d.exists()                                                                      # 都进了总账，文件夹没了

    # 决定：每填一格、每次停下来问、没问就做了的（勾声明、交上去）各一条；放行没问的打开、下一步不写
    ds = [r["payload"] for r in rows(lh, "chat.decision")]
    assert sorted((d["point"], d["basis"], d["chose"]) for d in ds) == sorted([
        ("fill", "about_me", "「姓」填「ZHANG」"), ("fill", "about_me", "「称谓」填「Mr」"), ("fill", "self", "「职业」填「学生」"), ("fill", "said", "「入境日期」填「2027-03-01」"),
        ("fill", "page", "「停留天数」填「30」"), ("fill", "self", "「住处」填「酒店」"), ("act", "self", "勾上「我声明以上内容属实」（同意条款）"),
        ("ask", "said", f"按「支付 ¥680」：停下来问你，你没点头，说「{FIX}」"), ("fill", "said", "「职业」填「会计」"),
        ("fill", "said", "「紧急联系人」填「陈桂芳」"), ("ask", "said", "按「支付 ¥680」：停下来问你，你点了头"), ("act", "self", "按「提交申请」（提交）"),
        ("remember", "said", "记下了（关于你）：妈妈叫陈桂芳")])
    why = {d["chose"]: d["why"] for d in ds}
    assert why["「职业」填「学生」"] == "没找到依据，我猜的：没写，按年纪猜的" and why["「停留天数」填「30」"] == "网页上写的「本次最多停留 30 天。」"
    assert why["「称谓」填「Mr」"] == "“关于我”里的 f2「生日 1991 年 7 月 23 日，男，中国国籍」；推出来的：f2 写着男"
    assert why["「姓」填「ZHANG」"].startswith("“关于我”里的 f1「") and not any("你点了头" in why[x] for x in ("勾上「我声明以上内容属实」（同意条款）", "按「提交申请」（提交）"))
    ask = next(d for d in ds if d["point"] == "ask")
    assert "680" in ask["detail"]["asked"] and ask["detail"]["answer"] == FIX and ds[0]["model"] == "编的模型"

    # 他改了一格：挂到原来那条上，算“它错了”，只记不问
    [c] = [r["payload"] for r in rows(lh, "chat.correction")]
    assert (c["action"], c["before"], c["after"], c["counts"], c["point"], c["where"]) == ("refill", "学生", "会计", True, "fill", {"by": "errand", "said": "职业写错了，我是会计。"})
    assert learn.consider(lh.app, datetime.now().astimezone()) == 0 and not rows(lh, "chat.learn")

    # App：一件一行，猜的、推的分开数；点进去没问就做了的在最前，然后是猜的，再是推的
    derived = {d["chose"] for d in ds if d["point"] == "fill" and not d["detail"]["exact"]}
    app = lh.client()
    page = app.decisions()
    [row] = page["decisions"]
    assert (row["point"], row["id"], row["chose"]) == ("errand", f"errand/{RUN}", f"{SITE}：办完了，填了 7 处，猜了 1 处，推了 {len(derived)} 处，你改了 1 处，问过你 2 次，没问你就做了 2 处（提交 1、同意条款 1），按了「支付 ¥680」「提交申请」")
    assert {k: v for k, v in row["errand"].items() if k != "verdict"} == {"id": RUN, "site": SITE, "title": "签证申请", "filled": 7, "guessed": 1, "corrected": 1, "asked": 2,
                                                                       "pressed": ["支付 ¥680", "提交申请"], "unsure": ["下一步"], "over": True, "said": SAID}
    v = row["errand"]["verdict"]
    assert (v["verdict"], v["missing"], v["why"]) == ("办完了", [], []) and {k: v["requirements"][1][k] for k in ("id", "text", "status")} == {"id": "r2", "text": "交上去", "status": "satisfied"}
    assert (page["week"]["mine"]["fill"], page["week"]["corrected"]) == (2, 1) and page["freshness"]["mac:errand"]
    detail = app.decisions(**{"errand_id": RUN})
    rest = ["「姓」填「ZHANG」", "「称谓」填「Mr」", "「入境日期」填「2027-03-01」", "「停留天数」填「30」", "「职业」填「会计」", "「紧急联系人」填「陈桂芳」"]
    assert "「称谓」填「Mr」" in derived and [d["chose"] for d in detail["decisions"]] == [
        "勾上「我声明以上内容属实」（同意条款）", "按「提交申请」（提交）", "还按过，没认出是交、发、删这几类的：「下一步」", "「住处」填「酒店」", *sorted(rest, key=lambda x: x not in derived),
        f"按「支付 ¥680」：停下来问你，你没点头，说「{FIX}」", "按「支付 ¥680」：停下来问你，你点了头", "记下了（关于你）：妈妈叫陈桂芳"]
    [fixed] = next(d for d in detail["decisions"] if d["chose"] == "「职业」填「会计」")["corrections"]
    assert fixed["line"] == "你改了：从「学生」改成「会计」，办事的时候说的「职业写错了，我是会计。」" and detail["errand"] == row["errand"]

    # 检索：一件事一篇
    lh.env.project()
    hit = lh.env.http.get("/v1/search", params={"q": "职业"}, headers=lh.env.r.headers).json()["results"][0]
    assert (hit["kind"], hit["title"]) == ("errand.doc", f"办事 {SITE} 签证申请")
    whole = lh.env.http.get(f"/v1/records/{hit['seq']}", headers=lh.env.r.headers).json()["errand"]
    assert whole["id"] == RUN and "「职业」填「会计」（你 " in whole["text"] and "；先填过「学生」）" in whole["text"]
    assert "「称谓」填「Mr」（“关于我”里的 f2「生日 1991 年 7 月 23 日，男，中国国籍」；推出来的：f2 写着男）" in whole["text"]
    assert "它自己做的：\n勾上「我声明以上内容属实」（同意条款）：它自己做的，没停下来问你；它的理由：必填\n按「提交申请」（提交）：它自己做的，没停下来问你\n还按过，" in whole["text"]
    assert "办完了没有：\n办完了（做了 14 步以后判的）\nr1 每页必填的都填了：办到了，" in whole["text"] and "编号 VN20270301A" in whole["text"]


def test_the_hour_is_the_one_where_he_was(lh):
    """“几点”照那条记录自己的时区写，不照这台机器的；他回它停下来问的那一句，带上它问的。"""
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, f"填 https://{SITE}/ ，护照号码 EA1234567")
    run.env["TZ"] = "Asia/Tokyo"
    run.finish("你有没有犯罪记录？")
    run.hook("UserPromptSubmit", prompt="没有", submitted_prompt="没有", prompt_id="s########1")
    run.put("e1", T, "有无犯罪记录").filled("e1", "没有", "said", "没有")
    read_all(lh)
    lh.env.project()
    [d] = [r["payload"] for r in rows(lh, "chat.decision")]
    said = rows(lh, "errand.step")[-1]["payload"]["cites"][0]["t_ms"] / 1000
    want = f"你 {datetime.fromtimestamp(said, ZoneInfo('Asia/Tokyo')):%H:%M} 说的「没有」；那里没有一模一样的字，是推出来的"
    assert d["why"] == want
    doc = lh.scalar("SELECT body FROM search_docs WHERE kind = 'errand.doc'")
    assert f"「有无犯罪记录」填「没有」（{want}）" in doc and "\n（它问：你有没有犯罪记录？）没有\n" in doc


def test_a_wrong_derivation_counts_as_its_mistake(lh):
    Model.answer = worked_out
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID).facts().put("e1", T, "称谓")
    run.filled("e1", "Mr", "guess", "f2 写着男")
    run.hook("UserPromptSubmit", prompt="称谓用博士", submitted_prompt="称谓用博士", prompt_id="s########1")
    run.filled("e1", "Dr", "guess", "你说「称谓用博士」，英文是 Dr")                                      # 推的，取自他刚说的
    read_all(lh)
    [c] = [r["payload"] for r in rows(lh, "chat.correction")]
    assert (c["before"], c["after"], c["counts"], c["where"]) == ("Mr", "Dr", True, {"by": "errand", "said": "称谓用博士"})


def test_erase_one_errand(lh, env, monkeypatch):
    """按编号删：预演什么都不改；真删以后总账、决定、更正、检索里都没有了，从他的话里记下的事也没有了。"""
    do_it(lh)
    read_all(lh)
    env.project()
    args = lambda **k: type("A", (), {"what": "errand", "id": RUN, "turns": False, "execute": False, **k})      # noqa: E731
    c = lh.client()
    assert [d["errand_id"] for d in c.decisions()["decisions"]] == [RUN]
    cursor = c.sync("0")["cursor"]
    before = env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL")
    kinds = lambda: env.scalar("SELECT string_agg(DISTINCT kind, ' ' ORDER BY kind) FROM records WHERE source_id = 'mac:errand' AND erased_by IS NULL")      # noqa: E731
    assert {*kinds().split()} >= {"errand.needs", "errand.page", "errand.run", "errand.said", "errand.step", "errand.verdict"}
    out = erase.text(erase.cli(args(), lh.settings, env.pool))
    assert "预演" in out and f"办的一件事 {RUN}" in out and "记住的事：1 条跟着删掉" in out
    assert env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL") == before
    out = erase.text(erase.cli(args(execute=True), lh.settings, env.pool))
    assert "已删除" in out and kinds() is None                                                       # 存下的网页、拆的要求、结论跟着删
    left = env.scalar("SELECT string_agg(payload::text, ' ') FROM records WHERE erased_by IS NULL")
    assert not any(x in left for x in ("ZHANG", "会计", "陈桂芳", "酒店", SITE))
    for table in ("search_docs", "chunks"):
        assert env.scalar(f"SELECT count(*) FROM {table} WHERE kind = 'errand.doc'") == 0                # 当场就没了，不等投影器
    env.project()
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'errand.doc'") == 0 and env.scalar("SELECT count(*) FROM errand_seen") == 0
    assert "陈桂芳" not in (lh.tmp / "关于我.md").read_text()
    (gone,) = [i["erased"] for i in c.sync(cursor)["items"] if i["type"] == "erased"]                 # App 照着重新取“它替你定的”
    assert gone["errands"] == [RUN] and gone["memory"] == ["f1"] and gone["conversations"] == []
    assert c.decisions()["decisions"] == []


def ask_gemini(run: Run, n: int, question: str, states: list[dict]) -> None:
    """难题问 Gemini 的一次，照 expert.py 记的写进总账（真的走一遍在 test_errand_expert.py）。"""
    gate = "import json, sys, gate\na = {}\nfor x in json.load(sys.stdin):\n    a = gate.asked(a | x.pop('new', {}), **x)\ngate.post()"
    states[0]["new"] = {"id": f"g{n}", "t_ms": 1_797_900_000_000 + n, "question": question, "model": "编的模型", "prompt": "errand-1"}
    subprocess.run([sys.executable, "-c", gate], cwd=ERRAND, env=run.env, input=json.dumps(states), text=True, check=True, capture_output=True)


def test_what_gemini_was_asked(lh, env):
    """难题问 Gemini：一次一条决定，带发出去的全文和回答；检索里放真名的问话和回答，不放代号的；删这件事时一起删干净。"""
    run = do_it(lh, close=False)
    out = lambda t: {"outgoing": {"model": "gemini-4-neon-xhigh", "text": f"固定的话\n\n{t}"}, "codes": [{"code": "<人物1>", "value": "陈桂芳", "type": "人物"}]}      # noqa: E731
    private = lambda *items: {"items": [*items], **sensitive.decide([*items], dict.fromkeys(sensitive.TOPICS, {"send": None, "why": None, "wait": False}))}      # noqa: E731
    none, mine = private(), private({"what": "<人物1>办签证", "topic": "status", "his": True})
    ask_gemini(run, 1, "陈桂芳邀请我，选哪一项？", [{"state": "doing"}, {"state": "doing", **out("<人物1>邀请我,选哪一项?"), "sensitive": none},
                                       {"state": "done", "sent": True, "answer_raw": "<人物1>邀请的选探亲。", "answer": "陈桂芳邀请的选探亲。", "took_ms": 4000}])
    ask_gemini(run, 2, "陈桂芳的签证怎么写？", [{"state": "asking", **out("<人物1>的签证怎么写?"), "sensitive": mine}, {"state": "refused", "answered": "别发"}])
    ask_gemini(run, 3, "会计算哪一类？", [{"state": "failed", "error": "本机模型连不上，换不了代号"}])
    run.finish()
    run.hook("SessionEnd", reason="prompt_input_exit")
    lh.wait(lambda: sum(r["payload"]["point"] == "gemini" for r in rows(lh, "chat.decision")) == 3)
    read_all(lh)
    ds = {d["refs"][0]["id"].split("/")[1]: d for r in rows(lh, "chat.decision") for d in [r["payload"]] if d["point"] == "gemini"}
    assert (ds["g1"]["basis"], ds["g1"]["chose"]) == ("self", "难题问 Gemini：陈桂芳邀请我，选哪一项？\n答了")
    assert ds["g1"]["detail"]["asked"] == "发出去的全文：\n固定的话\n\n<人物1>邀请我,选哪一项?\n\n回答（代号已经换回真名）：\n陈桂芳邀请的选探亲。"
    assert ds["g2"]["basis"] == "said" and "你没点头，说「别发」，没有发" in ds["g2"]["chose"] and "〈身份和居留〉（陈桂芳办签证）" in ds["g2"]["why"] and not ds["g2"]["detail"]["asked"]
    assert ds["g3"]["chose"].endswith("没有发：本机模型连不上，换不了代号") and not ds["g3"]["detail"]["sent"]

    c = lh.client()
    [row] = c.decisions()["decisions"]
    assert "，问过 Gemini 3 次，" in row["chose"], row["chose"]
    shown = [d for d in c.decisions(errand_id=RUN)["decisions"] if d["point"] == "gemini"]
    assert [d["chose"].split("\n")[0] for d in shown] == ["难题问 Gemini：陈桂芳邀请我，选哪一项？", "难题问 Gemini：陈桂芳的签证怎么写？", "难题问 Gemini：会计算哪一类？"]
    assert "<人物1>邀请我" in shown[0]["detail"]["asked"] and "陈桂芳邀请的选探亲" in shown[0]["detail"]["asked"]
    env.project()
    doc = env.scalar("SELECT string_agg(body, ' ') FROM search_docs WHERE kind = 'errand.doc'")
    assert "难题问过 Gemini 的：" in doc and "问：陈桂芳邀请我，选哪一项？\n答：陈桂芳邀请的选探亲。" in doc and "<人物1>" not in doc and "固定的话" not in doc

    args = type("A", (), {"what": "errand", "id": RUN, "turns": False, "execute": True})
    erase.cli(args, lh.settings, env.pool)
    left = env.scalar("SELECT string_agg(payload::text, ' ') FROM records WHERE erased_by IS NULL")
    assert not any(x in left for x in ("陈桂芳", "<人物1>", "探亲", "换不了代号"))
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'errand.ask' AND erased_by IS NULL") == 0
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'errand.doc'") == 0 and c.decisions()["decisions"] == []


def test_erase_by_time_takes_the_whole_errand(lh, env):
    """时间窗碰到一条，整件删：清单里抄着前面填的。亲手改过的那条记住的事，改的那一版留着。"""
    do_it(lh)
    read_all(lh)
    path = lh.tmp / "关于我.md"
    path.write_text(path.read_text().replace("妈妈叫陈桂芳", "妈妈叫陈桂芳，住青岛"))
    memory.sync(lh.app.memory_files())
    t = env.scalar("SELECT t_event FROM records WHERE kind = 'errand.step' ORDER BY t_event LIMIT 1")
    s = erase.Scope(t, t + timedelta(milliseconds=1), source="mac:errand")
    c = lh.client()
    cursor = c.sync("0")["cursor"]
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, s, env.ctx.blobs))
    assert rep["errands"] == 1 and rep["memory"] == {"gone": 0, "kept": 1} and "整件一起删" in erase.text(rep)
    erase.execute(env.pool, env.ctx.blobs, s, by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert env.scalar("SELECT count(*) FROM records WHERE source_id = 'mac:errand' AND erased_by IS NULL") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.decision', 'chat.correction') AND erased_by IS NULL AND payload->'errand'->>'id' IS NOT NULL") == 0
    assert "妈妈叫陈桂芳，住青岛" in path.read_text()
    assert [i["erased"]["errands"] for i in c.sync(cursor)["items"] if i["type"] == "erased"] == [[RUN]] and c.decisions()["decisions"] == []


def test_half_done_errand_folder_goes_too(lh, env):
    run = do_it(lh, close=False)
    read_all(lh)
    out = erase.text(erase.cli(type("A", (), {"what": "errand", "id": RUN, "turns": False, "execute": True}), lh.settings, env.pool))
    assert "这一次的文件夹" in out and not run.d.exists()


def test_an_errand_still_running_when_erased_stays_erased(lh, env, ledger):
    """办到一半时按时间段删了它：那边还没停，接着填的、他接着说的，送来都拒收；这一次的文件夹跟着删，不只是按编号删的时候。"""
    run = do_it(lh, close=False)
    read_all(lh)
    ledger.down = True
    run.hook("UserPromptSubmit", prompt="护照号写 kd7X", submitted_prompt="护照号写 kd7X", prompt_id="s########2")      # 记在文件夹里，没送出去
    late = [json.loads(x) for x in (run.d / "ledger.jsonl").read_text().splitlines()][json.loads((run.d / "sent.json").read_text())["n"]:]
    assert late and "kd7X" in json.dumps(late)
    ledger.down = False
    t = env.scalar("SELECT t_event FROM records WHERE kind = 'errand.step' ORDER BY t_event LIMIT 1")
    rep = erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(milliseconds=1), source="mac:errand"), by="测试", screenpipe=None,
                        errands=Path(lh.settings.errand_dir), memory_files=lh.app.memory_files())
    assert rep["errands"] == 1 and not run.d.exists() and not any(rep["pending"].values())
    more = [{**late[0], "ext_id": f"{RUN}/t99", "kind": "errand.step", "payload": {**late[0]["payload"], "value": "kd7Y"}}]
    out = env.w.upload([*late, *more])
    assert out["refused"] == len(late) + 1 and out["new"] == 0
    env.project()
    assert env.scalar("SELECT count(*) FROM records WHERE source_id = 'mac:errand' AND erased_by IS NULL") == 0
    assert everywhere(env, ("kd7",), env.ctx.blobs.root, Path(lh.settings.errand_dir)) == {}
    assert env.w.upload([{**late[0], "ext_id": "2026-12-21-090000/s1", "payload": {**late[0]["payload"], "errand": "2026-12-21-090000"}}])["new"] == 1      # 别的事照收


def test_the_folder_is_removed_after_a_crash(lh, env, monkeypatch):
    """提交以后、删文件夹以前进程没了：记着没做完，常驻的后台活接着删。编号是别人编的（../）时不碰文件夹。"""
    run = do_it(lh, close=False)
    read_all(lh)
    env.w.upload([{"source": "mac:errand", "kind": "errand.run", "ext_id": "../run", "t_event_ms": 1_797_900_000_000, "payload": {"errand": "..", "state": "over"}}])
    folder = Path(lh.settings.errand_dir)
    with monkeypatch.context() as m:
        m.setattr(erase, "drop_errands", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            erase.execute(env.pool, env.ctx.blobs, erase.Scope(source="mac:errand"), by="测试", screenpipe=None,
                          errands=folder, memory_files=lh.app.memory_files())
    assert run.d.exists()
    job = erase.RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"))
    env.ctx.erase_rules, env.ctx.errands = lh.tmp / "删除规则.md", folder
    with env.pool.connection() as conn:
        assert erase._pending(conn)["errand_folders"] == 1
    job.step()
    assert not run.d.exists() and folder.exists() and lh.tmp.exists()
    with env.pool.connection() as conn:
        assert not any(erase._pending(conn).values())


def test_erasing_one_errand_leaves_the_others_and_waits_for_its_window(lh, env):
    """同一秒开了两件，删一件：它的文件夹没了，另一件的还在、接着办。删的那件窗口还开着：它接着做的都拦下，不把文件夹建回来；
    Qwen Code 自己建回来的，常驻的后台活再删；窗口关了才算删干净。"""
    window = subprocess.Popen(["qwen", "60"], executable="/bin/sleep")
    try:
        root, runs = Path(lh.settings.errand_dir), []
        for x in (f"2026-12-24-090000-{window.pid}", f"2026-12-24-090000-9{window.pid}"):      # 哪个的编号都不是另一个的开头
            (root / x).mkdir(parents=True)
            runs.append(Run(root / x, f"填 https://{SITE}/ ，{FIX}").facts().put("e1", T, "职业"))
        mine, other = runs
        out = erase.text(erase.cli(type("A", (), {"what": "errand", "id": mine.d.name, "turns": False, "execute": True}), lh.settings, env.pool))
        assert str(mine.d) in out and str(other.d) not in out.split() and "窗口还开着" in out and not mine.d.exists()
        assert (other.d / "id.txt").read_text() == other.d.name and other.filled("e1", "会计", "said", "我是会计")[0] == "allow"
        assert env.scalar("SELECT array_agg(DISTINCT payload->>'errand') FROM records WHERE source_id = 'mac:errand' AND erased_by IS NULL") == [other.d.name]

        p = mine.gate("PreToolUse", tool_name="mcp__errand__fill", tool_input={"ref": "e1", "value": "会计", "basis": "said", "source": "我是会计"}, tool_use_id="t1")
        assert p.returncode == 2 and "彻底删除" in p.stderr and not mine.d.exists()
        (mine.d / "qwen/tmp/clipboard").mkdir(parents=True)
        job = erase.RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"))
        env.ctx.erase_rules, env.ctx.errands = lh.tmp / "删除规则.md", root
        left = lambda: env.scalar("SELECT count(*) FROM errand_folders")      # noqa: E731
        job.step()
        assert not mine.d.exists() and left() == 1 and other.d.exists()
        window.kill()
        window.wait()
        (mine.d / "qwen").mkdir(parents=True)
        job.step()
        assert not mine.d.exists() and left() == 0 and other.d.exists()
    finally:
        window.kill()
        window.wait()


def test_erase_an_errand_that_never_reached_the_ledger(lh, env, ledger):
    """一条都没送进总账的（收件接口停着）：按编号删，文件夹删掉，以后送来也拒收。"""
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    (folder / "ledger.jsonl").write_text("kd7")
    out = erase.text(erase.cli(type("A", (), {"what": "errand", "id": RUN, "turns": False, "execute": True}), lh.settings, env.pool))
    assert "这一次的文件夹" in out and not folder.exists()
    said = {"source": "mac:errand", "kind": "errand.said", "ext_id": f"{RUN}/s1", "t_event_ms": 1_797_900_000_000, "payload": {"errand": RUN, "said": "kd7"}}
    assert env.w.upload([said])["refused"] == 1


def test_recorded_late_and_the_model_down(lh, env, ledger):
    """收件接口停着时拦下；本地模型连不上：填的、问的照写，他说的话等它回来再摘。"""
    lh.local.down = True
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, FIX + f" https://{SITE}/").facts().put("e1", T, "职业")
    run.filled("e1", "会计", "said", "我是会计")
    lh.wait(lambda: rows(lh, "chat.decision"))
    ledger.down = True
    assert run.pre("fill", {"ref": "e1", "value": "学生", "basis": "guess", "source": "x"})[0] == "deny"
    run.hook("SessionEnd", reason="other")
    assert run.d.exists() and not rows(lh, "chat.fact") and not rows(lh, "errand.run")
    ledger.down, lh.local.down = False, False
    subprocess.run([sys.executable, "gate.py", "over"], cwd=ERRAND, env=run.env, check=True)
    lh.wait(lambda: rows(lh, "chat.fact"))                                                         # 有新记录，后台醒了
    read_all(lh)
    assert not run.d.exists() and len(rows(lh, "chat.decision")) == 2 and len(rows(lh, "errand.run")) == 1


def test_what_he_pasted_is_not_what_he_said(lh):
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID)
    run.hook("UserPromptSubmit", submitted_prompt="照这个填 [Pasted Content 1301 chars]", prompt_id="s########1",
             prompt="照这个填 \n<clipboard-paste>\n我妈叫陈桂芳\n</clipboard-paste>\n")
    read_all(lh)
    assert rows(lh, "errand.said")[1]["payload"]["said"] == "照这个填 我妈叫陈桂芳" and not rows(lh, "chat.fact")
    assert all("陈桂芳" not in p for p in lh.local.asked(REMEMBER))


def test_words_put_in_while_it_works_are_his_words(lh):
    """它干活时他插进来的一句（Qwen Code 不给他亲手打的那一份）：和别的话一样，记进总账、从里面记事。"""
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID)
    run.hook("UserPromptSubmit", prompt="我妈叫陈桂芳", prompt_id="s########1")
    read_all(lh)
    row = rows(lh, "errand.said")[1]["payload"]
    assert row["said"] == row["typed"] == "我妈叫陈桂芳" and "loose" not in row
    assert len(rows(lh, "chat.fact")) == 1


def test_decisions_fold_errands_and_names(lh):
    """办的事一件一行、名字一共一行，别的照旧一条一条；翻页不重不漏；mine 只留有过猜的那件和它自己判的名字。"""
    def decision(point: str, chose: str, basis: str = "self", **more) -> dict:
        return decisions.record(point, chose, basis, "编的", by="code", conversation_id=None, **more)
    app = lh.client()
    for n in range(3):
        lh.app.write([decision("name", f"名字{n}", detail={"name": f"名字{n}", "verdict": ["隐私", "公开", "拿不准"][n], "kind": "人物", "found": []})], since=None)
        lh.app.write([decision("time", f"时间{n}")], since=None)
    lh.app.write([decision("name", "名字0 又判了一次", basis="said", detail={"name": "名字0", "verdict": "公开", "kind": "人物", "found": []})], since=None)
    tend(lh.app)                                         # 判过的写进词典：认他说的是谁要读它
    do_it(lh)
    read_all(lh)
    one = app.decisions()["decisions"]
    assert [d["point"] for d in one] == ["errand", "names", "time", "time", "time"]
    assert (one[1]["chose"], one[1]["why"], one[1]["count"]) == ("名字（3 个）", "哪些是你的隐私：公开 2 个、拿不准 1 个", 3)
    got, before = [], None
    while True:
        p = app.decisions(**{"limit": 2, **({"before": before} if before else {})})
        got, before = got + p["decisions"], p["decisions"][-1]["seq"]
        if not p["more"]:
            break
    assert got == one
    names = app.decisions(**{"point": "name"})["decisions"]
    assert [d["chose"] for d in names] == ["名字0 又判了一次", "名字2", "名字1"]
    mine = app.decisions(**{"mine": True})["decisions"]
    assert [d["point"] for d in mine] == ["errand", "time", "names", "time", "time"] and mine[2]["chose"] == "名字（2 个）"
    assert [d["chose"] for d in app.decisions(**{"point": "name", "mine": True})["decisions"]] == ["名字2", "名字1"]
    assert app.decisions(**{"errand_id": "没有这件"})["errand"] is None


# ───────────── 没停下来问就做了的：照 docs/protocol.md「办事」的样子直接记进总账，不经关卡 ─────────────

PAGE = {"state": "done", "url": f"https://{SITE}/apply", "site": SITE, "title": "签证申请", "page": "提交", "group": "", "on": None, "new_site": None, "why": None,
        "kind": None, "note": None, "insisted": None, "model": "编的模型", "prompt": "errand-2"}
NOWHERE = PAGE | {"url": None, "site": None, "title": None, "page": None, "group": None, "kind": "command"}


def click(on: str | None, kind: str | None = None, **more) -> dict:
    return PAGE | {"do": "click", "on": on, "kind": kind, "changed": True, "download": None} | more


def cell(on: str, value: str, basis: str = "said", **more) -> dict:
    return PAGE | {"do": "fill", "on": on, "cell": f"提交|{on}", "value": value, "basis": basis, "source": "照这个填", "cites": [], "exact": True} | more


def ran(command: str, **more) -> dict:
    return NOWHERE | {"do": "run", "command": command, "for": "看看装没装", "exit": 0, "ms": 5, "running": False, "output": "kd7 一大段输出"} | more


def put_in(lh: Lh, *payloads: dict, kind: str = "errand.step", at: str = "t", start: int = 1) -> list[dict]:
    """一条一条记进总账，等秘书后台读完、投影器跑完。回总账里的这几条。"""
    now = int(time.time() * 1000)
    lh.env.w.upload([{"source": "mac:errand", "kind": kind, "ext_id": f"{RUN}/{at}{n}", "t_event_ms": now + n, "t_captured_ms": now + n, "tz_offset_min": 0,
                      "payload": {"errand": RUN, **p}} for n, p in enumerate(payloads, start)])
    lh.wait(lambda: errands.next_waiting(lh.app) is None)
    lh.env.project()
    assert lh.scalar("SELECT count(*) FROM projection_errors") == 0
    return rows(lh, kind)


def chosen(lh: Lh, point: str) -> dict[str, dict]:
    return {p["chose"]: p for r in rows(lh, "chat.decision") for p in [r["payload"]] if p["point"] == point}


def body(lh: Lh) -> str:
    return lh.scalar("SELECT body FROM search_docs WHERE kind = 'errand.doc'")


ACTS = [
    (click("提交申请", "submit"), "按「提交申请」（提交）"),
    (click("发送", "send"), "按「发送」（发送）"),
    (click(None, "delete"), "按那个没写字的按钮（删除）"),
    (click("同意并继续", "agree"), "按「同意并继续」（同意条款）"),
    (click("创建账号", "register"), "按「创建账号」（注册）"),
    (click("登录", "login"), "按「登录」（登录）"),
    (click("导出", "submit", download={"path": "/Users/x/Downloads/a.pdf", "bytes": 120}), "按「导出」，下载了 /Users/x/Downloads/a.pdf（120 字节）（提交）"),
    (cell("我同意条款", "勾上", "guess", source="必填", kind="agree"), "勾上「我同意条款」（同意条款）"),
    (cell("签名", "ZHANG", "about_me", kind="sign", cites=[{"id": "f1", "line": "护照上的名字：ZHANG"}]), "「签名」填「ZHANG」（签名）"),
    (PAGE | {"do": "upload", "on": "护照照片", "kind": "upload", "path": "/Users/x/a.jpg", "bytes": 9, "sha256": "ab", "shown": "a.jpg"}, "把 /Users/x/a.jpg 传到「护照照片」（9 字节）"),
    (PAGE | {"do": "password", "on": "密码", "kind": "login", "account": "li@example.com", "from": "keychain"}, "在「密码」填密码（账号 li@example.com，用的是钥匙串里存着的）"),
    (PAGE | {"do": "answer", "kind": "delete", "message": "确定删除？", "ok": True}, "网页弹出「确定删除？」，点确定（删除）"),
    (PAGE | {"do": "answer", "message": "离开这一页？", "ok": False}, "网页弹出「离开这一页？」，点取消"),
    (ran("which cloudflared", exit=1), "跑命令 which cloudflared（退出码 1）"),
    (click("保存草稿", insisted="没做：按了要重填"), "按「保存草稿」"),
    (PAGE | {"do": "open", "insisted": "没做：网址里带着你的号码"}, f"打开 https://{SITE}/apply"),
]


def test_what_it_did_without_asking(lh):
    """没停下来问就做了的，一处一条「它自己做的」，写着是哪一类；没有一条说是你点了头。App 那一行、点进去、检索里都有。"""
    put_in(lh, {"said": SAID, "typed": "", "asked": None}, kind="errand.said", at="s")
    put_in(lh, *(p for p, _ in ACTS), PAGE | {"do": "open"}, click("下一步"), click("下一步"), click(None), click("PDF", download={"path": "/Users/x/Downloads/b.pdf", "bytes": 7}), cell("职业", "会计", "guess"))
    acts = chosen(lh, "act")
    assert list(acts) == [x for _, x in ACTS] and list(chosen(lh, "fill")) == ["「职业」填「会计」"] and not chosen(lh, "ask")
    assert all(d["basis"] == "self" and d["why"].startswith("它自己做的，没停下来问你") and "点了头" not in d["why"] and d["detail"]["asked"] is None for d in acts.values())
    why = {x: d["why"].removeprefix("它自己做的，没停下来问你") for x, d in acts.items()}
    assert why["勾上「我同意条款」（同意条款）"] == "；它的理由：必填" and why["「签名」填「ZHANG」（签名）"] == "；填的取自“关于我”里的 f1「护照上的名字：ZHANG」"
    assert why["按「保存草稿」"] == "；先拦过一次（按了要重填），它坚持" and why["跑命令 which cloudflared（退出码 1）"] == "；为什么跑：看看装没装"

    app = lh.client()
    [row] = app.decisions()["decisions"]
    assert row["chose"] == (f"{SITE}：填了 1 处，猜了 1 处，问过你 0 次，没问你就做了 16 处（提交 2、发送 1、删除 2、同意条款 2、签名 1、注册 1、上传 1、登录 2、跑命令 1、别的 3），"
                            "按了「提交申请」「发送」「没写字的按钮」「同意并继续」「创建账号」「导出」「网页弹出「确定删除？」，点确定（删除）」")
    assert row["basis"] == "self" and row["errand"]["unsure"] == ["下一步", "下一步", "没写字的按钮", "PDF", "保存草稿"]
    one = app.decisions(errand_id=RUN)["decisions"]
    loose = "还按过，没认出是交、发、删这几类的：「下一步」 2 次、「没写字的按钮」、「PDF」，下载了 /Users/x/Downloads/b.pdf（7 字节）"
    assert [d["chose"] for d in one] == [*(x for _, x in ACTS), loose, "「职业」填「会计」"] and {d["point"] for d in one[:-1]} == {"act"}
    assert app.decisions(mine=True)["decisions"] == [row] and app.decisions()["week"]["mine"]["fill"] == 1          # 照他的话办的事不算进“它自己定的”那个数
    doc = body(lh)
    assert all(f"\n{x}：它自己做的，没停下来问你" in doc for _, x in ACTS) and f"\n{loose}\n填的：\n「职业」填「会计」" in doc and "停下来问过你的" not in doc


def test_not_known_to_be_done_is_not_told_as_done(lh):
    """做成没有不知道的、网页没变的、还在跑的、没拿到退出码的，都写明。没做成的不算做了。"""
    put_in(lh, click("提交申请", "submit", late=True), click("发送", "send", changed=False), ran("sleep 900", exit=None, running=True), ran("make", exit=None),
           PAGE | {"do": "upload", "on": "照片", "kind": "upload", "path": "/Users/x/a.jpg", "bytes": 9, "sha256": "ab", "shown": ""},
           PAGE | {"do": "click", "on": "注册", "kind": "register", "state": "failed", "error": "按钮不见了"}, PAGE | {"do": "click", "on": "删除", "kind": "delete", "state": "denied"},
           click("保存", changed=False))
    told = ["按「提交申请」（做成没有不知道）（提交）", "按「发送」（网页看着没变）（发送）", "跑命令 sleep 900（到最后看的时候还在跑）", "跑命令 make（没拿到退出码）",
            "把 /Users/x/a.jpg 传到「照片」（9 字节）（网页上没看到它的名字）"]
    assert list(chosen(lh, "act")) == told and len(rows(lh, "chat.decision")) == 5
    [row] = lh.client().decisions()["decisions"]
    assert row["chose"] == f"{SITE}：没问你就做了 5 处（提交 1、发送 1、上传 1、跑命令 2；2 处做成没有不知道），按了「提交申请（做成没有不知道）」「发送（网页看着没变）」"
    assert row["errand"]["unsure"] == ["保存（网页看着没变）"]
    assert all(x in body(lh) for x in told) and "「保存（网页看着没变）」" in body(lh) and not any(x in body(lh) for x in ("「注册」", "「删除」"))


def test_a_result_that_came_late(lh):
    """按了停，先记成做成没有不知道，工具的回话晚到了、说做成了：同一步只算一处，照后来的写。"""
    put_in(lh, click("提交申请", "submit", late=True))
    put_in(lh, click("提交申请", "submit"))
    app = lh.client()
    assert [d["chose"] for d in app.decisions(errand_id=RUN)["decisions"]] == ["按「提交申请」（提交）"]
    assert app.decisions()["decisions"][0]["chose"] == f"{SITE}：没问你就做了 1 处（提交 1），按了「提交申请」"


def test_what_broke_half_way(lh):
    """放行了、断在中间的：说还没有下文，不说没提交，也不说做了；补记了结果，就照结果说。以前那一版的照旧。"""
    start = {"changed", "download"}
    doing = {k: v for k, v in click("提交申请", "submit", state="doing").items() if k not in start}
    put_in(lh, cell("职业", "会计"), doing, {k: v for k, v in ran("make", state="doing").items() if k not in ("exit", "ms", "running", "output")},
           {k: v for k, v in click("支付 ¥680", "pay", state="asking", why="付 ¥680").items() if k not in start})
    app = lh.client()
    [row] = app.decisions()["decisions"]
    assert row["chose"].endswith("，没看到提交") and row["errand"]["pressed"] == [] and row["errand"]["unsure"] == ["提交申请（还没有下文）", "支付 ¥680（还没有下文）"]
    half = "做到一半、还没有下文的：按「提交申请」、跑的一条命令、按「支付 ¥680」（停下来问过你）"
    assert [d["chose"] for d in app.decisions(errand_id=RUN)["decisions"]] == [half, "「职业」填「会计」"] and f"它自己做的：\n{half}\n" in body(lh)
    put_in(lh, click("提交申请", "submit", late=True), PAGE | {"do": "run", "state": "failed", "error": "断了"}, PAGE | {"do": "click", "on": "支付 ¥680", "kind": "pay", "state": "refused", "why": "付 ¥680"}, start=2)
    [row] = app.decisions()["decisions"]
    assert row["chose"].endswith("（提交 1；1 处做成没有不知道），按了「提交申请（做成没有不知道）」") and row["errand"]["unsure"] == [] and "还没有下文" not in body(lh)


def test_paying_is_what_he_nodded_to(lh):
    """付钱是停下来问过的：他没点头的、点了头的都在“问过你”里，不在“它自己做的”里。"""
    ask = {"why": "要在 visa.example.com 上付 ¥680。\n付给：签证中心"}
    put_in(lh, PAGE | {"do": "click", "on": "支付 ¥680", "kind": "pay", "state": "refused", "answer": "太贵了", **ask}, click("支付 ¥600", "pay", late=True, **ask))
    assert list(chosen(lh, "ask")) == ["按「支付 ¥680」：停下来问你，你没点头，说「太贵了」", "按「支付 ¥600」（做成没有不知道）：停下来问你，你点了头"] and not chosen(lh, "act")
    [row] = lh.client().decisions()["decisions"]
    assert row["chose"].endswith("问过你 2 次，按了「支付 ¥600（做成没有不知道）」") and row["errand"]["pressed"] == ["支付 ¥600（做成没有不知道）"]
    assert "停下来问过你的：\n按「支付 ¥680」：你没点头，说「太贵了」\n按「支付 ¥600」（做成没有不知道）：你点了头" in body(lh) and "它自己做的" not in body(lh)


def test_where_a_value_was_found(lh):
    """查到的（总账里的记录、文件、命令的输出）、从图里看的、它坚持的、在他没提过的网站上填的，依据里都写明。"""
    line = {"line": "护照号码 EA1234567"}
    put_in(lh, cell("护照号码", "EA1234567", "found", cites=[{"found": "mcp__local-helper__search", "seq": 41, **line}]), cell("证件号", "EA1234567", "found", cites=[{"found": "read_file", **line}]),
           cell("版本", "2.1", "found", cites=[{"found": "run", "line": "version 2.1"}], stranger=True), cell("签发地", "北京", "found", source="护照.jpg", note="从图里看的", insisted="没做：没法对字"))
    fills = chosen(lh, "fill")
    assert [(d["basis"], d["why"]) for d in fills.values()] == [
        ("found", "你的记录里查到的「护照号码 EA1234567」（记录 41）"), ("found", "文件里查到的「护照号码 EA1234567」"), ("found", "命令的输出里查到的「version 2.1」；这个网站你没提过"),
        ("found", "它说的出处「护照.jpg」；从图里看的；先拦过一次（没法对字），它坚持")]
    assert fills["「版本」填「2.1」"]["detail"]["stranger"] and "「签发地」填「北京」（它说的出处「护照.jpg」；从图里看的；先拦过一次（没法对字），它坚持）" in body(lh)
    [row] = lh.client().decisions()["decisions"]
    assert (row["chose"], row["basis"]) == (f"{SITE}：填了 4 处，猜了 0 处，问过你 0 次，还没提交", "found")


def test_an_errand_that_only_ran_commands(lh):
    """只跑了命令的：不说填了几处、提没提交；输出不抄进检索，指到那条记录。"""
    [step] = put_in(lh, ran("ls ~/Downloads"))
    [row] = lh.client().decisions()["decisions"]
    assert row["chose"] == "这台 Mac：没问你就做了 1 处（跑命令 1）" and row["errand"]["pressed"] == [] and "kd7" not in json.dumps(rows(lh, "chat.decision")[0]["payload"])
    assert body(lh) == f"办事\n它自己做的：\n跑命令 ls ~/Downloads（退出码 0）：它自己做的，没停下来问你；为什么跑：看看装没装；输出在记录 {step['seq']}"


def test_a_press_nobody_knows_is_not_told_as_not_submitted(lh):
    """填了、又按过认不出是哪一类的，在网页弹的框里点了确定，或者填完网页自己走了：不说“没提交”。"""
    put_in(lh, cell("职业", "会计", left=True))
    app = lh.client()
    assert app.decisions()["decisions"][0]["chose"].endswith("，没看到提交")
    put_in(lh, cell("职业", "会计"), start=2)
    assert app.decisions()["decisions"][0]["chose"].endswith("，还没提交")
    put_in(lh, PAGE | {"do": "answer", "kind": "delete", "message": "确定删除？", "ok": False}, start=3)          # 点了取消：没删
    assert "点取消：它自己做的" in body(lh)
    assert app.decisions()["decisions"][0]["chose"].endswith("（别的 1），还没提交")
    put_in(lh, PAGE | {"do": "answer", "message": "继续？", "ok": True}, start=4)
    assert app.decisions()["decisions"][0]["chose"].endswith("（别的 2），没看到提交")


def test_a_press_with_no_name_for_it(lh):
    put_in(lh, cell("职业", "会计"), click("好"))
    [row] = lh.client().decisions()["decisions"]
    assert row["chose"].endswith("，没看到提交") and row["errand"]["unsure"] == ["好"]


def test_he_let_it_run_an_erase(lh):
    """命令停下来问过的：不说填了几处、提没提交。"""
    put_in(lh, ran("local-helper erase errand 2026-12-20-160000 --execute", why="这条命令彻底删除"))
    [row] = lh.client().decisions()["decisions"]
    assert row["chose"] == "这台 Mac：问过你 1 次" and list(chosen(lh, "ask")) == ["跑命令 local-helper erase errand 2026-12-20-160000 --execute（退出码 0）：停下来问你，你点了头"]


def test_he_took_back_a_tick_it_made(lh):
    """它自己勾的同意，他后来说不要：改的挂在它自己做的那一条上，算它错了；同一格只剩现在的样子。"""
    put_in(lh, cell("我同意条款", "勾上", "guess", source="必填", kind="agree"))
    put_in(lh, cell("我同意条款", "不勾", cites=[{"t_ms": int(time.time() * 1000) + 5000, "pasted": False, "line": "条款别勾"}]), start=2)
    [c] = [r["payload"] for r in rows(lh, "chat.correction")]
    assert (c["before"], c["after"], c["counts"], c["point"]) == ("勾上", "不勾", True, "act")
    [d] = lh.client().decisions(errand_id=RUN)["decisions"]
    assert (d["point"], d["chose"], len(d["corrections"])) == ("fill", "不勾「我同意条款」", 1)
    assert "同意条款）" not in body(lh) and "；先填过「勾上」" in body(lh)


def test_what_it_said_at_the_end(lh):
    """它每一轮末尾说的话进检索：没找到依据的几句标出来。"""
    put_in(lh, {"session": "s", "turn": 0, "told": "", "reply": "表交上去了，邮件没有发。\n这个网站不能退款。", "unfounded": [{"claim": "这个网站不能退款", "why": "网页上没有这句"}]}, kind="errand.reply", at="a")
    assert body(lh) == "办事\n它说的：\n表交上去了，邮件没有发。\n这个网站不能退款。\n（没找到依据：「这个网站不能退款」，网页上没有这句）"
    assert not rows(lh, "chat.decision")


def test_the_place_of_a_step_does_not_tell_what_is_in_it():
    """删除的报告里说在哪一处，不带内容。"""
    places = [work.place("errand.step", p) for p, _ in ACTS]
    assert places[8:14] == ["填「签名」", "传到「护照照片」的文件", "「密码」填的密码", "网页弹的一个框", "网页弹的一个框", "跑的一条命令"] and places[6] == "按「导出」"
    assert work.place("errand.reply", {"reply": "kd7"}) == "它说的话"


# ───────────── 以前的写法 ─────────────

OLD = json.loads(Path(__file__).with_name("errand_a431764.json").read_text())      # a431764 那一版的代码写的两件事（编的）：一件办到交，一件做到一半窗口没了；seen：那一版的后台处理过的
HALF = "2026-12-20-160000"


@pytest.fixture()
def old(env, tmp_path, ledger):
    """总账里已经有那两件事，入口才起来。"""
    with env.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, tz_offset_min, t_captured, device_id, batch_sha256, payload) OVERRIDING SYSTEM VALUE"
            " SELECT seq, source_id, kind, ext_id, record_content(payload, false, t_event, NULL, tz_offset_min, '[]'), t_event, tz_offset_min, t_captured, device_id, 'old', payload"
            " FROM jsonb_populate_record(NULL::records, %s)", [(json.dumps(r),) for r in OLD["records"]])
        cur.execute("SELECT setval(pg_get_serial_sequence('records', 'seq'), max(seq)) FROM records")
        cur.executemany("INSERT INTO errand_seen (record_seq) VALUES (%s)", [(n,) for n in OLD["seen"]])
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def test_what_the_old_version_wrote_is_still_read(old):
    """升级以前办的事：检索、决定、明细、单条记录都读得出，少的那几样不替它编；后台不当成没处理的，记过的不再记一遍，
    只给他说的每一句补认一次说没说别往外说；还删得掉。"""
    steps = [r["payload"] for r in OLD["records"] if r["kind"] == "errand.step"]
    assert {p["state"] for p in steps} >= {"doing", "done", "asking", "denied", "failed"} and not any({"typed", "form", "late", "left", "whose"} & set(p) for p in steps)
    now = lambda: Counter((r["kind"], r["ext_id"]) for r in everything(old, "source_id = 'secretary' AND payload->'cause'->>'by' IS DISTINCT FROM 'fill'"))      # noqa: E731  fill：记着的一行补看一遍发不发云端（memory.py）
    before, app = now(), old.client()
    old.app.read_errands()
    assert errands.next_waiting(old.app) is None and not old.local.asked(REMEMBER)
    assert now() - before == Counter(("audit.remember", r["ext_id"]) for r in OLD["records"] if r["kind"] == "errand.said")
    assert [r["payload"]["stay"] for r in everything(old, "kind = 'audit.remember' AND payload ? 'stay'")] == [False] * 5
    old.env.project()
    assert old.scalar("SELECT count(*) FROM projection_errors") == 0
    docs = {r["ext_id"]: r["body"].split("\n") for r in everything(old, "kind = 'errand.doc'", "search_docs")}
    assert set(docs) == {RUN, HALF}
    assert [docs[RUN][n] for n in (3, 6, 12, 14, 15, 17)] == [
        "日期一律写成日在前，接着办", "要你看：交完看到确认页和申请号；把要付的钱、约的时间、下一步告诉你（做了 16 步以后判的）", "「姓」填「ZHANG」（“关于我”里的 f1「护照上的名字：ZHANG MINGYUAN」）",
        "「职业」填「会计」（你 07:13 说的「我是会计」；先填过「学生」）", "「入境日期」填「2027-03-01」（你 07:13 说的「2027-03-01 出发」）", "「住处」填「酒店」（没找到依据，我猜的：没说住哪，游客多半住酒店）"]
    half, whole = [d["chose"] for d in app.decisions()["decisions"] if d["point"] == "errand"]
    assert half == "visa.example.com：没办完（差 3 条），填了 2 处，猜了 0 处，推了 1 处，问过你 0 次，还没提交"
    assert whole == "visa.example.com、help.example.net：要你看，填了 8 处，猜了 1 处，推了 1 处，你改了 1 处，问过你 4 次，按了「提交申请」"
    for id in (RUN, HALF):
        one = app.decisions(errand_id=id)
        wrote = {p["detail"].get("cell") or p["errand"]["step"] for r in OLD["records"] if r["kind"] == "chat.decision" for p in [r["payload"]] if p["errand"]["id"] == id}
        assert len(one["decisions"]) == len(wrote)          # 一格填了两回的是一行
        assert not any({"typed", "whose", "left", "late"} & set(d["detail"]) for d in one["decisions"])
    for r in OLD["records"]:
        assert old.env.r.get(f"/v1/records/{r['seq']}")["payload"] == r["payload"]
    erase.cli(type("A", (), {"what": "errand", "id": RUN, "turns": False, "execute": True}), old.settings, old.env.pool)
    old.env.project()
    assert [r["ext_id"] for r in everything(old, "kind = 'errand.doc'", "search_docs")] == [HALF]


def everything(lh, where: str, table: str = "records") -> list[dict]:
    with lh.env.pool.connection() as conn:
        return conn.execute(f"SELECT * FROM {table} WHERE {where}").fetchall()


def test_a_folder_the_old_version_left(old):
    """那一版没给文件夹写记号：新的关卡认不出是不是 ./do 建的，什么都不做，也不删。"""
    d = Path(old.settings.errand_dir) / HALF
    d.mkdir(parents=True)
    for name, text in OLD["folder"].items():
        (d / name).write_text(text)
    run = Run.__new__(Run)
    run.d, run.n, run.items = d, 50, {}
    run.env, run.state = {**os.environ, "ERRAND_RUN": str(d), "LOCAL_HELPER_ERRAND_DIR": str(d.parent), "PYTHONDONTWRITEBYTECODE": "1"}, json.loads(OLD["folder"]["state.json"])
    p = run.gate("PreToolUse", tool_name="mcp__errand__look", tool_input={}, tool_use_id="t51")
    assert p.returncode == 2 and "里面没有 id.txt" in p.stderr
    p = subprocess.run([sys.executable, "gate.py", "over"], cwd=ERRAND, env=run.env, text=True, capture_output=True)
    assert p.returncode == 1 and "什么都没做，也没删" in p.stderr
    assert {f.name for f in d.iterdir()} == {*OLD["folder"], "state.json"}


def test_what_he_asked_to_have_noted_and_was_not_is_told(lh, monkeypatch):
    """他说「记一下……」、没记成的：一样写进 noted.txt，一处一行；写的是给他看的话，不是给云端的备注。"""
    asks = ["- 他让记一下「钥匙」，没说清记什么，没记。请问他要记的是哪一句。", "- 他还让记一下「周三\n交水费」，没单独记：他同时在说记着的一条不对。请问他要不要另记一条。"]
    real = remember.Hear._run
    monkeypatch.setattr(remember.Hear, "_run", lambda self: (real(self), setattr(self, "asks", asks))[0])
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID)
    read_all(lh)
    lh.wait(lambda: (run.d / "noted.txt").exists())                                                # 先记进总账，再写这一行
    assert (run.d / "noted.txt").read_text() == "没记：你让记一下「钥匙」，没说清记什么，没记。\n没记：你还让记一下「周三 交水费」，没单独记：你同时在说记着的一条不对。\n"
