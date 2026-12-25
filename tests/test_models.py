"""哪件活用哪个本地模型（models.py、vision.py）：换型号不用重启、不重做、不来回换，等着不算断了，没问成说得出是哪一种。
模型那头是 basalt.py 那个真的 HTTP 服务，上面两个型号。话全是编的。"""

from __future__ import annotations

import json
import threading
import time
from datetime import timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from basalt import MISTRAL, QWEN, Basalt, status, text_of
from conftest import DSN, note, serving
from test_screen_descriptions import Clock, shot

from local_helper import cli, db, models, vision
from local_helper.config import ROOT, Settings
from local_helper.gateway import Gateway
from local_helper.models import HOME, JOBS, THINK_TOKENS, Choice, Model, qwen_code
from local_helper.projections import describe, summary, worker
from local_helper.projections.errand import SOURCE as ERRAND
from local_helper.projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from local_helper.projections.registry import REGISTRY
from local_helper.projections.worker import BACK, GIVE, POLL, Worker
from local_helper.secretary import GATEWAY, MESSAGE, SERVER, ledger
from local_helper.vision import QUIET, STRING, CutOff, Later, ModelUnavailable, Rejected, Silent, TooLong, Vision, asking, schema

ASK = [{"type": "text", "text": "编的问话"}]
ONE = schema(answer=STRING)


def filled(s: dict):
    """照 Schema 随便填一份。"""
    kind = s["type"][0] if isinstance(s.get("type"), list) else s.get("type")
    if "enum" in s:
        return s["enum"][0]
    return {"object": lambda: {k: filled(v) for k, v in s.get("properties", {}).items()}, "array": list, "string": lambda: "编的", "integer": lambda: 1,
            "number": lambda: 1, "boolean": lambda: False}[kind]()


def said(model: str, body: dict) -> dict:
    return filled(body["response_format"]["json_schema"]["schema"])


@pytest.fixture()
def basalt():
    s = Basalt(said, loaded=MISTRAL)
    yield s
    s.shutdown()
    s.server_close()


def choosing(tmp_path: Path, basalt: Basalt, default: str = MISTRAL, **jobs: str) -> Vision:
    v = Vision(basalt.url, default, choice=tmp_path / "choice.json")
    for job, name in jobs.items():
        v.choice.use(name, job)
    return v


# ───────────── 只有一处说了算 ─────────────

def test_the_choice_is_one_file_read_every_time(tmp_path, basalt):
    """换型号不用重启：别的进程写了文件，下一件活就用新的；正做着的一件用它开始时的那个。重新起来还在。"""
    v = choosing(tmp_path, basalt)
    assert {v.on(j).model for j in JOBS} == {MISTRAL}
    doing = v.on("summary")
    Choice(tmp_path / "choice.json", "别的").use(QWEN, "summary")                    # 另一个进程里的 local-helper model
    assert (v.on("summary").model, v.on(HOME).model, doing.model) == (QWEN, MISTRAL, MISTRAL)
    c = Choice(tmp_path / "choice.json", MISTRAL)
    c.use(QWEN)
    assert {c.of(j) for j in JOBS} == {QWEN}                                         # 全换：单独定过的也跟着
    c.use(MISTRAL, "scan")
    c.reset("scan")
    assert c.of("scan") == QWEN
    c.reset()
    assert {c.of(j) for j in JOBS} == {MISTRAL}                                      # 回到 .env 里的那个
    with pytest.raises(ValueError, match="没有「聊天」这件活"):
        v.on("聊天")


def test_the_command(tmp_path, basalt, monkeypatch, capsys):
    for k, x in {"VISION_URL": basalt.url, "VISION_MODEL": MISTRAL, "MODEL_CHOICE": str(tmp_path / "choice.json")}.items():
        monkeypatch.setenv(f"LOCAL_HELPER_{k}", x)
    run = lambda *a: (cli.main(["model", *a]), capsys.readouterr())           # noqa: E731
    code, out = run()
    assert code == 0 and all(j in out.out for j in JOBS)
    (mine,) = [x for x in out.out.splitlines() if x.strip().startswith(MISTRAL)]
    assert all(x in mine for x in ("加载着", "65,536", "能看图", "low、high、max（关不掉）")) and "524,288" in out.out
    code, out = run("use", "没有这个型号")
    assert code == 1 and "服务上没有" in out.err and MISTRAL in out.err and not (tmp_path / "choice.json").exists()
    code, out = run("use", QWEN, "--for", "privacy")
    assert code == 0 and "privacy 和对话用的不是一个型号：对话里用到它们就要换一次型号" in out.out
    code, out = run("use", QWEN, "--for", "summary")
    assert "summary 和对话用的不是一个型号" in out.out and Choice(tmp_path / "choice.json", MISTRAL).of("summary") == QWEN
    assert run("reset", "--for", "summary")[0] == run("use", QWEN)[0] == run("reset")[0] == 0
    assert run("settings", str(tmp_path / "run/qwen-code.json"))[1].out == f"{MISTRAL}\n"
    assert basalt.asked == [] and basalt.loads == []                                 # 看、换都不碰模型
    basalt.shutdown()
    basalt.server_close()
    code, out = run()
    assert code == 1 and "连不上模型" in out.err and "answer" in out.out              # 服务没开也看得到哪件活用哪个


def test_what_a_model_can_do_comes_from_the_server():
    qwen, mistral = (Model(n, c, True, e, "high", "loaded") for n, c, e in ((QWEN, 524_288, ("none", "low", "high", "xhigh")), (MISTRAL, 65_536, ("low", "high", "max"))))
    assert [qwen.effort(x) for x in ("none", "low", "medium", "max")] == ["none", "low", "low", "xhigh"]
    assert [mistral.effort(x) for x in ("none", "low", "medium", "xhigh")] == ["low", "low", "low", "high"]
    assert (qwen.thinking("none"), qwen.thinking("low"), mistral.thinking("none")) == (0, THINK_TOKENS, THINK_TOKENS)
    assert mistral.room(8000, "none") == 40_000 - 512 and Model("小的", 16_384, None, (), None, "").room(1024, "low") == 16_384 - 1024 - THINK_TOKENS - 512
    assert Model.read({"id": "x", "architecture": {"input_modalities": []}}).images is None and Model.read({"id": "x", "architecture": {"input_modalities": ["text"]}}).images is False
    bare = Model.read({"id": "没见过的"})
    assert (bare.context, bare.images, bare.efforts, bare.effort("low")) == (None, None, (), None) and bare.room(1024, "none") > 30_000


def test_settings_for_qwen_code():
    """./ask、./do：多长的上下文、几档思考照服务说的，它自己知道到哪儿该压缩。排队、换型号要等好几分钟：它不能当断了。
    它数汉字数少了，照平常留 3.2 万给回答，4 万多 token 的提示就超过 6.5 万的上下文、被拒：回答最多占四分之一。"""
    d = qwen_code(Model(MISTRAL, 65_536, True, ("low", "high", "max"), "high", "loaded"), "http://x/v1", None)
    (p,) = d["modelProviders"]["openai"]
    assert (d["model"]["name"], p["id"], p["baseUrl"], p["generationConfig"]["contextWindowSize"]) == (MISTRAL, MISTRAL, "http://x/v1", 65_536)
    assert int(d["env"]["QWEN_STREAM_IDLE_TIMEOUT_MS"]) >= 1_800_000 and d["env"]["QWEN_STREAM_MAX_LIFETIME_MS"] == "0"
    assert d["env"]["QWEN_CODE_MAX_OUTPUT_TOKENS"] == str(65_536 // 4)
    assert p["capabilities"]["reasoning"] | {"efforts": ["low", "high", "max"], "defaultEffort": "high", "canDisable": False} == p["capabilities"]["reasoning"]
    big = qwen_code(Model(QWEN, 524_288, True, ("none", "low", "high", "xhigh"), "high", "loaded"), "http://x/v1", "k")
    (q,) = big["modelProviders"]["openai"]
    assert "QWEN_CODE_MAX_OUTPUT_TOKENS" not in big["env"]
    assert q["capabilities"]["reasoning"]["efforts"] == ["low", "high", "xhigh"] and "canDisable" not in q["capabilities"]["reasoning"]
    (bare,) = qwen_code(Model.read({"id": "没见过的"}), "http://x/v1", None)["modelProviders"]["openai"]
    assert bare["capabilities"] == {"vision": False} and "contextWindowSize" not in bare["generationConfig"]


# ───────────── 问一次 ─────────────

def test_thinking_does_not_eat_the_answer(tmp_path, basalt):
    """关不掉思考的型号：思考的另加，回答不断在半截；想要的档位写成它有的。记下的型号是真写了它的那个。"""
    v = choosing(tmp_path, basalt, summary=QWEN)
    for job, name, effort, most in ((HOME, MISTRAL, "low", 40 + THINK_TOKENS), ("summary", QWEN, "none", 40)):
        a = v.on(job)
        ans, usage, _ = a.ask(ASK, 40, schema=ONE)
        body = basalt.asked[-1]
        assert ans == {"answer": "编的"} and usage["prompt_tokens"] == 4 and a.model == body["model"] == name
        assert (body["reasoning_effort"], body["max_tokens"]) == (effort, most)
    a = v.on(HOME)
    with pytest.raises(CutOff):
        list(a._pieces(ASK, 40, {}, None, ONE, "none"))                              # 不另加就是这样


def test_waiting_is_not_failing(tmp_path, basalt, monkeypatch):
    """排队、换型号比 SILENCE 长得多：keep-alive 来着就一直等，答得出来。什么都不来才是断了。"""
    monkeypatch.setattr(vision, "SILENCE", 0.3)
    basalt.load_s = 1.0
    v, got = choosing(tmp_path, basalt, summary=QWEN), []
    both = [threading.Thread(target=lambda j=j: got.append(v.on(j).ask(ASK, schema=ONE)[0])) for j in ("summary", HOME)]
    for t in both:
        t.start()
        time.sleep(0.1)
    for t in both:
        t.join(10)
    assert got == [{"answer": "编的"}] * 2 and basalt.loads == [QWEN, MISTRAL]
    basalt.mute = True
    with pytest.raises(Silent, match="没有动静"):
        v.on(HOME).ask(ASK, schema=ONE)


def test_a_refusal_says_why(tmp_path, basalt):
    a = choosing(tmp_path, basalt).on(HOME)
    with pytest.raises(TooLong, match="太长") as e:
        a.ask([{"type": "text", "text": "长" * 60_000}], 1024, schema=ONE)
    assert e.value.asker is a and basalt.asked == []
    with pytest.raises(TooLong):                                                     # 是这一件的错：模型好着
        asking(lambda: a.ask([{"type": "text", "text": "长" * 60_000}], 1024, schema=ONE))
    assert basalt.asked[-1]["max_tokens"] == 1


@pytest.mark.parametrize("path, body, why", [
    ("/v1/status", b"{}", "没有 loading"), ("/v1/status", b'{"loading": false, "swap": null, "model": "x"}', "没有 loaded"), ("/v1/status", b"[]", "不是该有的样子"),
    ("/v1/status", b"<html>", "不是该有的样子"), ("/v1/models", b"{}", "没有 data"), ("/v1/models", b'{"data": [{}]}', "没有 id"),
    ("/v1/models", b'{"data": [{"id": "other"}]}', "服务上没有 mistral-5-nano"), ("/tokenize", b"{}", "没有 tokens"),
    ("/v1/chat/completions", b"{}", "断了"), ("/v1/chat/completions", b"data: {}\n\n", "断了"), ("/v1/chat/completions", b"data: 5\n\n", "断了")])
def test_an_answer_that_lacks_what_we_need(tmp_path, path, body, why):
    """服务正在换程序、是别的服务：200，可是回答里缺了要用的。这会儿用不了，和连不上是一种（ModelUnavailable），不是程序出错。"""
    real = {"/v1/status": json.dumps(status(MISTRAL)).encode(), "/v1/models": json.dumps({"data": [{"id": MISTRAL}]}).encode(), "/tokenize": b'{"tokens": [1]}'}

    def handle(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body if r.url.path == path else real[r.url.path])
    v = Vision("http://x/v1", MISTRAL, transport=httpx.MockTransport(handle))
    a = v.on(HOME)
    with pytest.raises(ModelUnavailable, match=why):
        a.status(), a.tokens("字"), a.ask(ASK, schema=ONE)


def test_another_server_with_only_the_openai_endpoints():
    """别的服务程序，没有 /v1/status、/tokenize，型号也只有名字：对话照样问得成；后台要看状态，等着，说得出是什么没有。"""
    def handle(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "没见过的", "object": "model"}]})
        if r.url.path != "/v1/chat/completions":
            return httpx.Response(404, json={"error": "not found"})
        body = json.loads(r.content)
        assert "reasoning_effort" not in body and body["max_tokens"] == 64 + THINK_TOKENS
        return httpx.Response(200, content='data: {"choices": [{"delta": {"content": "{\\"answer\\": \\"编的\\"}"}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n'.encode())
    v = Vision("http://x/v1", "没见过的", transport=httpx.MockTransport(handle))
    assert v.on(HOME).ask(ASK, 64, schema=ONE)[0] == {"answer": "编的"}
    with pytest.raises(ModelUnavailable, match="/v1/status 返回 404"):
        v.status()


# ───────────── 不来回换 ─────────────

def test_the_background_waits_until_nobody_uses_it(tmp_path, basalt):
    """后台要用别的型号：有人用着、刚用过都等着（Later，不去换）；没人用满 QUIET 秒才换，换过去以后接着做不再等。
    后台自己的请求不算有人用。他一问，马上换回来，后台又等着。"""
    v = choosing(tmp_path, basalt, summary=QWEN)
    back, live = v.on("summary", background=True), v.on(HOME)
    with pytest.raises(Later):
        back.ask(ASK, schema=ONE)
    live.ask(ASK, schema=ONE)
    basalt.past = QUIET - 5
    v.his -= QUIET - 5                                                               # 一起往前拨
    with pytest.raises(Later):
        back.ask(ASK, schema=ONE)
    basalt.past, v.his = QUIET + 5, v.his - 10
    v.on("describe", background=True).ask(ASK, schema=ONE)                            # 后台用对话的型号：加载着，直接做，也不把等的时间清零
    basalt.past = QUIET + 5
    for _ in range(3):
        back.ask(ASK, schema=ONE)
    assert basalt.loads == [QWEN]
    with pytest.raises(Later):                                                       # 别的后台活不去打断它
        v.on("describe", background=True).ask(ASK, schema=ONE)
    live.ask(ASK, schema=ONE)
    with pytest.raises(Later):
        back.ask(ASK, schema=ONE)
    assert basalt.loads == [QWEN, MISTRAL]


def test_one_model_for_everything_never_waits(tmp_path, basalt):
    """全用一个型号：后台、对话谁都不等，也不看状态。"""
    v = choosing(tmp_path, basalt)
    v.on(HOME).ask(ASK, schema=ONE)
    v.on("summary", background=True).ask(ASK, schema=ONE)
    assert basalt.loads == [] and v.seen is None


def working(env, v: Vision) -> Worker:
    env.ctx.vision = v
    return Worker(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "screen_descriptions"), clock=Clock("2026-12-08T13:30:00"))


def drain(env, w: Worker) -> None:
    """一直做到它说要等。"""
    for _ in range(40):
        env.project()
        if w.step():
            return env.project()
    raise AssertionError("后台活停不下来")


def pages(env, minutes: range) -> None:
    env.w.upload([shot(env, f"2026-12-08T13:{m:02d}:00", f"编的 App {m}", "窗口", f"第 {m} 页的字", withheld=True) for m in minutes])


def asked(basalt: Basalt) -> list[str]:
    """真做了活的请求用的型号（保持加载的不算）。"""
    return [b["model"] for b in basalt.asked if b["max_tokens"] != 1]


def test_the_backlog_is_done_in_one_go(env, tmp_path, basalt):
    """描述用另一个型号：他用着的时候攒着，没人用了一次换过去、全做完，再换回对话的。"""
    v = choosing(tmp_path, basalt, describe=QWEN)
    w = working(env, v)
    pages(env, range(0, 12, 3))
    drain(env, w)
    assert basalt.loads == [] and "等对话空下来" in w.note and QWEN not in asked(basalt)
    basalt.past, v.his = QUIET + 60, 0
    for _ in range(4):
        env.project()
        assert w.step() == 0
    assert basalt.loads == [QWEN] and asked(basalt)[-4:] == [QWEN] * 4
    drain(env, w)
    basalt.past = BACK + 1
    w.step()
    assert basalt.loads == [QWEN, MISTRAL] and basalt.asked[-1]["max_tokens"] == 1    # 没有别的活：换回对话的，等着他问
    rows = env.r.get("/v1/segments", order="asc")["segments"]
    assert len(rows) == 4 and all(s["description"] for s in rows)


def test_the_background_gives_way_while_he_waits(env, tmp_path, basalt, monkeypatch):
    """他问的那一轮还没有结果、./do 正在办事：描述、总结、扫名字一件都不开始，不在一轮的两次请求中间插进来；完了接着做。"""
    w = working(env, choosing(tmp_path, basalt))
    pages(env, range(0, 9, 3))
    env.project()
    assert w.step() == 0 and asked(basalt) == []                                     # 保持加载
    said = ledger.record(MESSAGE, "m1", {"conversation_id": "c1", "message_id": "m1", "text": "编的问话", "turn": 1, "tz": "UTC"}, ledger.now_ms())
    turn = {"conversation": "c1", "turn": 1, "question": "编的问话"}

    def write(device: str, *recs: dict) -> None:
        with env.pool.connection() as conn:
            ledger.append(conn, env.ctx.blobs, device, list(recs), 1 << 20)
        env.project()
    write(SERVER, said)
    for status in (None, "sent"):                                                    # 还没答、发给云端了还没答完
        if status:
            write(GATEWAY, ledger.record(TURN, "c1/1", {**turn, "status": status}, ledger.now_ms(), source=GW_SOURCE))
        assert (w.step(), w.note) == (GIVE, "他在等回答：先不做") and asked(basalt) == []
    write(GATEWAY, ledger.record(TURN, "c1/1", {**turn, "status": "done"}, ledger.now_ms(), source=GW_SOURCE))
    assert w.step() == 0 and len(asked(basalt)) == 1

    env.w.upload([{"source": ERRAND, "kind": "errand.said", "ext_id": "r1/s1", "t_event_ms": ledger.now_ms(), "t_captured_ms": ledger.now_ms(), "payload": {"text": "编的事"}}])
    assert w.step() == GIVE and len(asked(basalt)) == 1
    with monkeypatch.context() as m:                                                 # 好一会儿没有动静：停下来问他了，不是在等模型
        m.setattr(worker, "DOING", timedelta(0))
        assert w.step() == 0 and len(asked(basalt)) == 2
    assert w.step() == GIVE
    env.w.upload([{"source": ERRAND, "kind": "errand.run", "ext_id": "r1", "t_event_ms": ledger.now_ms(), "t_captured_ms": ledger.now_ms(), "payload": {"state": "over"}}])
    assert w.step() == 0 and len(asked(basalt)) == 3                                 # 办完了：接着做


def test_nothing_loaded_is_loaded_for_the_conversation(env, tmp_path):
    s = Basalt(said, loaded=None)
    w = working(env, choosing(tmp_path, s, describe=QWEN))
    assert w.step() == 0 and s.loads == [MISTRAL]
    s.loaded = None                                                                  # 空闲太久被卸载了
    assert w.step() == 0 and s.loads == [MISTRAL, MISTRAL]
    s.shutdown()
    s.server_close()


def test_a_server_being_replaced_only_makes_it_wait(env, tmp_path):
    """/v1/status 回了 {}：后台活说得出是什么没有，好了接着做。"""
    now = {"status": {}}
    v = Vision("http://x/v1", QWEN, transport=serving(lambda r: httpx.Response(200, json=now["status"])))
    w = working(env, v)
    with pytest.raises(ModelUnavailable, match="没有 loading"):
        w.step()
    now["status"] = status(QWEN, swap={"to": QWEN})
    assert w.step() == POLL


# ───────────── 换型号、装上这一版，都不重做 ─────────────

DONE = """SELECT json_build_array((SELECT json_agg(d ORDER BY t_start) FROM screen_descriptions d), (SELECT json_agg(s ORDER BY level, t_start) FROM screen_summaries s),
                                  (SELECT json_agg(n ORDER BY n) FROM name_lines n))"""
MODEL_ROWS = ("screen_descriptions", "screen_summaries", "name_scan")


def test_switching_and_installing_redo_nothing(env, tmp_path, basalt):
    """以前的指纹里写着型号（qwen4-35b-a3b|…）。升级这一步（033）、换型号，写好的描述、总结、扫过的名字一条都不重做，还记着是谁写的；新来的用新的型号。"""
    basalt.loaded = QWEN
    v = choosing(tmp_path, basalt, QWEN)
    w = working(env, v)
    env.w.upload([note("n1", "编的：周五约了林晓雨", "2026-12-08T09:00:00")])
    pages(env, range(0, 9, 3))
    w.clock.t = Clock("2026-12-09T05:00:00").t
    drain(env, w)
    before, n = env.scalar(DONE), len(asked(basalt))
    assert all(before) and n >= 6 and set(asked(basalt)) == {QWEN}
    with env.pool.connection() as conn:                                              # 现在装着的那一版记下的样子
        conn.execute("UPDATE projections SET fingerprint = %s || fingerprint WHERE name = ANY(%s)", (f"{QWEN}|", list(MODEL_ROWS)))
        conn.execute("DELETE FROM schema_migrations WHERE version = 33")
    assert db.unapplied(DSN) == [33] and db.migrate(DSN) == [33] and db.unapplied(DSN) == []
    assert not env.scalar("SELECT bool_or(fingerprint LIKE '%%' || %s || '%%') FROM projections", QWEN)
    v.choice.use(MISTRAL)
    drain(env, w)
    assert env.scalar(DONE) == before and len(asked(basalt)) == n
    pages(env, [40])
    w.clock.t = Clock("2026-12-09T05:30:00").t
    drain(env, w)
    assert asked(basalt)[n:] and set(asked(basalt)[n:]) == {MISTRAL}
    assert env.scalar("SELECT json_agg(model ORDER BY t_start) FROM screen_descriptions") == [QWEN] * 3 + [MISTRAL]


def test_the_projector_does_not_start_before_the_upgrade(env, monkeypatch, capsys):
    """新的代码、没升级的库：指纹对不上，会全部重做。投影器不开始。"""
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version = 33")
    monkeypatch.setenv("LOCAL_HELPER_DSN", DSN)
    assert cli.main(["project"]) == 1 and "local-helper migrate" in capsys.readouterr().err
    db.migrate(DSN)


def test_what_is_kept_with_an_answer_is_who_wrote_it(env, tmp_path, basalt):
    """对话：每一轮记的是真答了它的那个型号；换型号从下一轮起。"""
    env.ctx.vision = v = choosing(tmp_path, basalt)
    s = Settings(dsn=DSN, blob_dir=str(tmp_path / "archive"), dictionary=str(tmp_path / "词典.md"), about_me=str(tmp_path / "关于我.md"), habits=str(tmp_path / "我的习惯.md"))
    for turn, name in ((1, MISTRAL), (2, QWEN)):
        v.choice.use(name)
        n = len(basalt.asked)
        *_, done = Gateway(env.pool, env.ctx, None, s, "x").ask("c", turn, "编的问题")
        assert done["answer"] == "编的" and {b["model"] for b in basalt.asked[n:]} == {name}
        assert env.scalar("SELECT payload->'models'->>'local' FROM records WHERE ext_id = %s ORDER BY seq DESC LIMIT 1", f"c/{turn}") == name


# ───────────── 放得下 ─────────────

def room(n: int):
    """一个字算一个 token，提示最多 n 个。"""
    return SimpleNamespace(room=lambda *a: n, tokens=len)


def test_a_long_hour_leaves_out_the_shortest():
    seg = lambda m, long: {"t_start": Clock(f"2026-12-08T13:{m:02d}:00").t, "t_end": Clock(f"2026-12-08T13:{m:02d}:{long:02d}").t,      # noqa: E731
                           "app": "编的 App", "window_name": "窗口", "what": f"第 {m} 件" + "长" * 200, "details": []}
    start = Clock("2026-12-08T13:00:00").t
    h = summary.Hour("编的", start, timezone.utc, [seg(m, 10 + m) for m in range(40)])
    whole = h.prompt()
    assert summary.fitted(h, whole, None, room(100_000)) == whole
    got = summary.fitted(h, whole, None, room(5000))
    assert 4500 < len(got) <= 5000 and "第 39 件" in got and "第 0 件" not in got
    listed = sum(f"第 {m} 件" in got for m in range(40))
    assert f"（放不下，还有 {40 - listed} 段更短的没列）" in got


def test_a_long_screen_keeps_the_top_of_every_frame():
    frames = [["甲" * 30], ["乙" * 3000], [], ["丙" * 1000, "丁" * 1000]]
    assert describe.fitted(frames, lambda t: True) == "\n".join(["甲" * 30, "乙" * 3000, "丙" * 1000, "丁" * 1000])
    got = describe.fitted(frames, lambda t: len(t) <= 1500)
    a, b, c, told = got.split("\n")
    assert a == "甲" * 30 and len(b) == len(c) > 500 and told.startswith(f"（放不下：每一屏只留开头 {len(b)} 字，一共少了 {3000 + 2001 - 2 * len(b)} 字")


def test_nothing_names_a_model():
    """型号、它的上下文、档位不写在程序里：只有说明里能提。"""
    import ast
    for p in [*(ROOT / "local_helper").rglob("*.py"), *(ROOT / "errand").rglob("*.py")]:
        tree = ast.parse(p.read_text())
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                assert QWEN not in n.value and MISTRAL not in n.value.replace("如 " + MISTRAL, ""), (p, n.lineno)
