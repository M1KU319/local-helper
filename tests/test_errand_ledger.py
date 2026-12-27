"""办的一件事从关卡到总账、到秘书后台、到 App 的接口、再到删掉：真的关卡（errand/gate.py 当钩子跑）、真的收件接口、真的入口、
真的数据库；本地模型是假的，浏览器这一头按 browser.mjs 写的 state.json 喂。数据全是编的。"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_errand import ERRAND, POST, SITE, Model, T, fake_model
from test_errand_check import Run, answers, report
from test_secretary import Lh
from errand import sites

from local_helper import erase, sensitive
from local_helper.secretary import decisions, learn, memory, names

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
    Model.answer = answers({"requirements": []}, needs=[], observed=report(step=13, obs="o13", lines=[DONE.splitlines()[2]]))
    yield Pipe
    server.shutdown()
    model.shutdown()


@pytest.fixture()
def lh(env, tmp_path, ledger):
    h = Lh(env, tmp_path)
    h.local.plan = lambda p: {"actions": [
        dict(tool="remember", kind="fact", line="妈妈叫陈桂芳", section="家人和朋友", starts=None, ends=None,
             version=None, replaces=None, values=[{"value":"陈桂芳", "type":"人物"}])]
        if "我妈叫陈桂芳" in p else [], "question":None}
    yield h
    h.stop()


def at(run: Run, page: str, **state) -> None:
    run.state |= {"page": page, "title": "签证申请", **state}
    run.items.clear()
    run.policies.clear()


def do_it(lh: Lh, *, close: bool = True) -> Run:
    """三页的假表单：有猜的、推的、问的，中途他改了一格、说了一句关于自己的事；交上去，看到确认页，这一轮末尾判办完了没有。"""
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID).facts()
    at(run, "基本信息")
    sites.designate(run.d, f"https://{SITE}/apply")
    assert run.pre("open", {"url": f"https://{SITE}/apply"})[0] == "allow"
    run.post("mcp__errand__open", {"url": f"https://{SITE}/apply"}, f"t{run.n}")
    run.put("e1", T, "姓", "f1").put("e2", T, "职业", "delegate").put("e3", "button", "下一步", "change", form=POST).put("e4", T, "称谓", "delegate")
    run.filled("e1", "ZHANG", "about_me", "f1")
    run.filled("e4", "Mr", "guess", "f2 写着男")
    run.filled("e2", "学生", "guess", "没写，按年纪猜的")
    assert run.pre("click", {"ref": "e3"})[0] == "ask"  # POST 可以改变远端状态
    run.progress("e3", {"姓": "ZHANG", "称谓": "Mr", "职业": "学生"})
    at(run, "行程")
    run.put("e1", T, "入境日期", "entry").put("e2", T, "停留天数", "delegate").put("e3", T, "住处", "delegate").put("e4", C, "我声明以上内容属实", "review")
    run.filled("e1", "2027-03-01", "said", "2027-03-01 出发")
    run.filled("e2", "30", "page", "本次最多停留 30 天")
    run.filled("e3", "酒店", "guess", "没说住哪，游客多半住酒店")
    assert run.filled("e4", "勾上", "guess", "必填")[0] == "ask"                                     # 声明：停下来问，他点了头
    at(run, "提交")
    run.put("e1", "button", "提交申请", "change", form=POST)
    say, asked = run.pre("click", {"ref": "e1"})                                                   # 他看了清单，没点头
    assert say == "ask" and "我猜的 4 处" in asked
    run.hook("UserPromptSubmit", prompt=FIX, submitted_prompt=FIX, prompt_id="s########1")
    at(run, "基本信息")
    run.put("e2", T, "职业", "entry").put("e5", T, "紧急联系人", "entry")
    run.filled("e2", "会计", "said", "我是会计")
    run.filled("e5", "陈桂芳", "said", "我妈叫陈桂芳")
    at(run, "提交")
    run.put("e1", "button", "提交申请", "change", form=POST)
    assert run.pre("click", {"ref": "e1"})[0] == "ask"                                              # 他点了头，交上了
    at(run, "提交成功", text=DONE)
    run.post("mcp__errand__click", {"ref": "e1"}, f"t{run.n}", f"点了「提交申请」。现在的页面：\n网址：https://{SITE}/done\n标题：签证申请\n{DONE}")
    if close:
        run.hook("Stop")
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


def test_one_errand_from_the_gate_to_the_app(lh):
    run = do_it(lh, close=False)
    read_all(lh)

    # 记下的事：写进 noted.txt（状态行和这一轮末尾显示），这一轮末尾说一遍
    assert (run.d / "noted.txt").read_text() == "已在本机记下 f1\n"
    say = run.hook("Stop")["systemMessage"]
    assert say.startswith("要你看：核实网站是否受理（页面声称已办理，网站受理情况未核实") and "页面编号「VN20270301A」" in say
    assert "勿重复提交" in say and DONE.splitlines()[2] in say and say.endswith("\n这一轮记下了 1 条：已在本机记下 f1")
    [fact] = rows(lh, "chat.fact")
    assert (fact["payload"]["origin"]["errand"], fact["payload"]["said_in"]) == ({"id": RUN, "step": f"{RUN}/s2"}, None)
    assert "妈妈叫陈桂芳" in (lh.tmp / "关于我.md").read_text()
    run.hook("SessionEnd", reason="prompt_input_exit")
    assert not run.d.exists()                                                                      # 都进了总账，文件夹没了

    # 决定：每填一格、每次停下来问各一条；放行没问的打开、点击不写
    ds = [r["payload"] for r in rows(lh, "chat.decision")]
    assert sorted((d["point"], d["basis"], d["chose"]) for d in ds) == sorted([
        ("fill", "about_me", "「姓」填「ZHANG」"), ("fill", "self", "「称谓」填「Mr」"), ("fill", "self", "「职业」填「学生」"), ("fill", "said", "「入境日期」填「2027-03-01」"),
        ("fill", "page", "「停留天数」填「30」"), ("fill", "self", "「住处」填「酒店」"), ("fill", "said", "勾上「我声明以上内容属实」"),
        ("ask", "said", "按「下一步」：停下来问你，你点了头"),
        ("ask", "said", f"按「提交申请」：停下来问你，你没点头，说「{FIX}」"), ("fill", "said", "「职业」填「会计」"),
        ("fill", "said", "「紧急联系人」填「陈桂芳」"), ("ask", "said", "按「提交申请」：停下来问你，你点了头"),
        ("remember", "said", "记下了（关于你）：妈妈叫陈桂芳")])
    assert {d["chose"] for d in ds if d["detail"].get("source_basis") == "guess"} == {
        "「职业」填「学生」", "「住处」填「酒店」", "「称谓」填「Mr」", "勾上「我声明以上内容属实」"}
    why = {d["chose"]: d["why"] for d in ds}
    assert why["「职业」填「学生」"] == "没找到依据，我猜的：没写，按年纪猜的" and why["「停留天数」填「30」"] == "网页上写的「本次最多停留 30 天」"
    assert why["「称谓」填「Mr」"] == "没找到依据，我猜的：f2 写着男"
    assert why["「姓」填「ZHANG」"].startswith("“关于我”里的 f1「") and "你点了头" in why["勾上「我声明以上内容属实」"]
    ask = next(d for d in ds if d["point"] == "ask" and d["detail"]["answer"] == FIX)
    assert "我猜的 4 处" in ask["detail"]["asked"] and ask["detail"]["answer"] == FIX and ds[0]["model"] == "编的模型"

    # 他改了一格：挂到原来那条上，算“它错了”，只记不问
    [c] = [r["payload"] for r in rows(lh, "chat.correction")]
    assert (c["action"], c["before"], c["after"], c["counts"], c["point"], c["where"]) == ("refill", "学生", "会计", True, "fill", {"by": "errand", "said": "我是会计"})
    assert learn.consider(lh.app, datetime.now().astimezone()) == 0 and not rows(lh, "chat.learn")

    # App：一件一行，猜的、推的分开数；点进去猜的在最前，再是推的
    app = lh.client()
    page = app.decisions()
    [row] = page["decisions"]
    assert (row["point"], row["id"], row["chose"]) == ("errand", f"errand/{RUN}", f"{SITE}：要你看，填了 8 处，猜了 2 处，你改了 1 处，问过你 4 次，按了「下一步」「提交申请」")
    assert {k: v for k, v in row["errand"].items() if k != "verdict"} == {"id": RUN, "site": SITE, "title": "签证申请", "filled": 8, "guessed": 2, "corrected": 1, "asked": 4,
                                                                       "pressed": ["下一步", "提交申请"], "unsure": [], "over": True, "said": SAID}
    v = row["errand"]["verdict"]
    assert (v["verdict"], v["missing"], v["why"]) == ("要你看", ["核实网站是否受理"], ["请核实网站记录，勿重复提交"])
    assert v["requirements"][1] == {"id": "r2", "text": "提交操作已派发", "status": "satisfied", "reason": "第 13 步按「提交申请」已派发"}
    assert v["requirements"][2]["status"] == "unknown" and "页面编号「VN20270301A」" in v["requirements"][2]["reason"]
    assert (page["week"]["mine"]["fill"], page["week"]["corrected"]) == (3, 1) and page["freshness"]["mac:errand"]
    detail = app.decisions(**{"errand_id": RUN})
    assert [d["chose"] for d in detail["decisions"]] == [
        "「称谓」填「Mr」", "「住处」填「酒店」", "勾上「我声明以上内容属实」", "「姓」填「ZHANG」", "「入境日期」填「2027-03-01」", "「停留天数」填「30」", "「职业」填「会计」",
        "「紧急联系人」填「陈桂芳」", "按「下一步」：停下来问你，你点了头", f"按「提交申请」：停下来问你，你没点头，说「{FIX}」", "按「提交申请」：停下来问你，你点了头", "记下了（关于你）：妈妈叫陈桂芳"]
    [fixed] = next(d for d in detail["decisions"] if d["chose"] == "「职业」填「会计」")["corrections"]
    assert fixed["line"] == "你改了：从「学生」改成「会计」，办事的时候说的「我是会计」" and detail["errand"] == row["errand"]

    # 检索：一件事一篇
    lh.env.project()
    hit = lh.env.http.get("/v1/search", params={"q": "职业"}, headers=lh.env.r.headers).json()["results"][0]
    assert (hit["kind"], hit["title"]) == ("errand.doc", f"办事 {SITE} 签证申请")
    whole = lh.env.http.get(f"/v1/records/{hit['seq']}", headers=lh.env.r.headers).json()["errand"]
    assert whole["id"] == RUN and "「职业」填「会计」（你 " in whole["text"] and "；先填过「学生」）" in whole["text"]
    assert "「称谓」填「Mr」（没找到依据，我猜的：f2 写着男）" in whole["text"]
    assert "办完了没有：\n要你看：核实网站是否受理；请核实网站记录，勿重复提交（做了 13 步以后判的）\nr1 每页必填的都填了：办到了，" in whole["text"] and "r3 核实网站是否受理：看不出，" + v["requirements"][2]["reason"] in whole["text"]


def test_a_wrong_derivation_counts_as_its_mistake(lh):
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID).facts().put("e1", T, "称谓", "delegate")
    run.filled("e1", "Mr", "guess", "f2 写着男")
    run.hook("UserPromptSubmit", prompt="称谓用博士", submitted_prompt="称谓用博士", prompt_id="s########1")
    run.filled("e1", "Dr", "guess", "你说「称谓用博士」，英文是 Dr")
    read_all(lh)
    assert not rows(lh, "chat.correction")  # 模型所作的翻译不能升级为原话。
    run.hook("UserPromptSubmit", prompt="称谓改成 Prof", submitted_prompt="称谓改成 Prof", prompt_id="s########2")
    run.filled("e1", "Prof", "said", "称谓改成 Prof")
    read_all(lh)
    [c] = [r["payload"] for r in rows(lh, "chat.correction")]
    assert (c["before"], c["after"], c["counts"], c["where"]) == ("Dr", "Prof", True, {"by": "errand", "said": "称谓改成 Prof"})


def test_erase_one_errand(lh, env, monkeypatch):
    """按编号删：预演什么都不改；真删以后总账、决定、更正、检索里都没有了，从他的话里记下的事也没有了。"""
    do_it(lh)
    read_all(lh)
    env.project()
    args = lambda **k: type("A", (), {"what": "errand", "id": RUN, "turns": False, "execute": False, **k})      # noqa: E731
    before = env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL")
    kinds = lambda: env.scalar("SELECT string_agg(DISTINCT kind, ' ' ORDER BY kind) FROM records WHERE source_id = 'mac:errand' AND erased_by IS NULL")      # noqa: E731
    assert kinds() == "errand.needs errand.page errand.run errand.said errand.step errand.verdict"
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
    assert lh.client().decisions()["decisions"] == []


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
    run.hook("Stop")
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
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, s, env.ctx.blobs))
    assert rep["errands"] == 1 and rep["memory"] == {"gone": 0, "kept": 1} and "整件一起删" in erase.text(rep)
    erase.execute(env.pool, env.ctx.blobs, s, by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    assert env.scalar("SELECT count(*) FROM records WHERE source_id = 'mac:errand' AND erased_by IS NULL") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.decision', 'chat.correction') AND erased_by IS NULL AND payload->'errand'->>'id' IS NOT NULL") == 0
    assert "妈妈叫陈桂芳，住青岛" in path.read_text()


def test_half_done_errand_folder_goes_too(lh, env):
    run = do_it(lh, close=False)
    read_all(lh)
    out = erase.text(erase.cli(type("A", (), {"what": "errand", "id": RUN, "turns": False, "execute": True}), lh.settings, env.pool))
    assert "办事的文件夹" in out and not run.d.exists()


def test_recorded_late_and_the_model_down(lh, env, ledger):
    """收件接口停着时拦下；本地模型连不上：填的、问的照写，他说的话等它回来再摘。"""
    lh.local.down = True
    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, FIX + f" https://{SITE}/").facts().put("e1", T, "职业", "entry")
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
    assert all("陈桂芳" not in p for p in lh.local.asked("只提取本人在办事时"))


def test_decisions_fold_errands_and_names(lh):
    """办的事一件一行、名字一共一行，别的照旧一条一条；翻页不重不漏；mine 只留有过猜的那件和它自己判的名字。"""
    def decision(point: str, chose: str, basis: str = "self", **more) -> dict:
        return decisions.record(point, chose, basis, "编的", by="code", conversation_id=None, **more)
    app = lh.client()
    for n in range(3):
        lh.app.write([decision("name", f"名字{n}", detail={"name": f"名字{n}", "verdict": ["隐私", "公开", "拿不准"][n], "kind": "人名", "found": []})], since=None)
        lh.app.write([decision("time", f"时间{n}")], since=None)
    lh.app.write([decision("name", "名字0 又判了一次", basis="said", detail={"name": "名字0", "verdict": "公开", "kind": "人名", "found": []})], since=None)
    names.tend(lh.app)          # 词典照总账里判过的名字补上，后台平常也是先做这一步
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
    judged = app.decisions(**{"point": "name"})["decisions"]
    assert [d["chose"] for d in judged] == ["名字0 又判了一次", "名字2", "名字1"]
    mine = app.decisions(**{"mine": True})["decisions"]
    assert [d["point"] for d in mine] == ["errand", "time", "names", "time", "time"] and mine[2]["chose"] == "名字（2 个）"
    assert [d["chose"] for d in app.decisions(**{"point": "name", "mine": True})["decisions"]] == ["名字2", "名字1"]
    assert app.decisions(**{"errand_id": "没有这件"})["errand"] is None


@pytest.mark.parametrize("claimed", [False, True])
def test_failed_click_does_not_invent_an_approval(lh, claimed):
    from errand import dispatch

    folder = Path(lh.settings.errand_dir) / RUN
    folder.mkdir(parents=True)
    run = Run(folder, SAID).put("e1", "button", "继续", "change", form=POST)
    args = {"ref": "e1"}
    assert run.pre("click", args)[0] == "ask"
    if claimed:
        dispatch.claim(run.d, "click", run.updated, run.state)
    run.hook("PostToolUseFailure", tool_name="mcp__errand__click", tool_input=args,
             tool_use_id=f"t{run.n}", error="合成故障")
    assert rows(lh, "errand.step")[-1]["payload"]["dispatched"] is claimed
    lh.wait(lambda: rows(lh, "chat.decision"))
    [d] = lh.client().decisions(errand_id=RUN)["decisions"]
    assert d["detail"]["agreed"] is (True if claimed else None)
    assert "合成故障" in d["chose"] and ("你点了头" in d["chose"]) is claimed and not d["detail"]["done"]
    assert ("未核验到派发" in d["chose"]) is not claimed
    lh.env.project()
    doc = lh.env.scalar("SELECT string_agg(body, ' ') FROM search_docs WHERE kind = 'errand.doc'")
    assert "合成故障" in doc and ("你点了头" in doc) is claimed
