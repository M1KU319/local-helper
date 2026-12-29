"""发给本机、局域网的明文不经过代理：系统开着代理（VPN、Clash）时，httpx 默认连 127.0.0.1 也走它。
一项查源码里每一处造客户端的地方，一项起一个真的假代理、设好代理的环境变量，把各条路都走一遍。话全是编的。"""

from __future__ import annotations

import ast
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anyio
import httpx
import pytest
import testdb
import uvicorn
from basalt import listing
from conftest import DSN, VISION_MODEL, note
from mcp.client import Client as MCP
from test_secretary import FakeLocal, Lh, follow, uid

from local_helper import auth, authorization, cli, mcp_server
from local_helper.client import Client
from local_helper.cloud import Cloud
from local_helper.authorization import ACCESS, ALLOW, ANALYZE, ANY, COLLECT, DENY, DISCLOSE, HERE, RETAIN, REVOKE
from local_helper.embedder import PROBE, OpenAICompatEmbedder
from local_helper.projections import request_replay
from local_helper.vision import Vision

ROOT = Path(__file__).resolve().parent.parent
# 只有这两处连外面，走 TLS，照系统的代理走。别处（包括以后新加的）一律直连
OUTSIDE = {"local_helper/cloud.py", "local_helper/secretary/push.py"}
MAKES = {"Client", "AsyncClient", "get", "options", "head", "post", "put", "patch", "delete", "request", "stream"}
OTHER = {"requests", "aiohttp", "urllib3", "websockets", "websocket", "http.client", "urllib.request"}   # 别的能联网的库：要用先想好代理
THOUGHT = {("scripts/relay.py", "http.client")}          # 它从来不看代理，连上就是直连；转一道的时候要盯着两头的套接字，哪头先断，httpx 拿不到


TREES = {str(p.relative_to(ROOT)): ast.parse(p.read_text(encoding="utf-8"))
         for d in ("local_helper", "collectors", "errand", "scripts") for p in sorted((ROOT / d).rglob("*.py"))}


def imports(tree: ast.AST) -> list[tuple[str, str | None]]:
    """引了哪些模块：（名字，换成了什么名字；from … import 的是 "from"）。"""
    return [x for n in ast.walk(tree) for x in (
        [(a.name, a.asname) for a in n.names] if isinstance(n, ast.Import)
        else [(m, "from") for a in n.names for m in (n.module, f"{n.module}.{a.name}")] if isinstance(n, ast.ImportFrom) else [])]


def test_nothing_goes_online_in_a_way_the_next_test_cannot_see():
    for path, tree in TREES.items():
        got = imports(tree)
        assert not {m for m, _ in got if (path, m) not in THOUGHT} & OTHER, f"{path} 用了别的联网的库"
        assert all(how is None for m, how in got if m == "httpx"), f"{path} 要写成 import httpx、httpx.Client(…)"


@pytest.mark.parametrize("path", [p for p, t in TREES.items() if any(m == "httpx" for m, _ in imports(t))])
def test_every_client_but_the_cloud_and_apple_goes_straight(path):
    bad = [n.lineno for n in ast.walk(TREES[path])
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
           and n.func.value.id == "httpx" and n.func.attr in MAKES
           and not any(k.arg == "trust_env" and isinstance(k.value, ast.Constant) and k.value.value is False for k in n.keywords)]
    assert not bad or path in OUTSIDE, f"{path} 第 {bad} 行没写 trust_env=False"


class Proxy:
    """假代理：收到的字节全记下，连上来的一律断开。"""

    def __init__(self):
        self.got: list[bytes] = []
        self.s = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.s.getsockname()[1]}"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            c.settimeout(2)
            try:
                self.got.append(c.recv(1 << 16))
            except OSError as e:
                self.got.append(repr(e).encode())
            c.close()


@pytest.fixture()
def proxy(monkeypatch):
    p = Proxy()
    for k in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(k, p.url)
        monkeypatch.setenv(k.upper(), p.url)
    for k in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    yield p
    p.s.close()


@contextmanager
def serving(app):
    """真的 uvicorn，随机端口。库的连接池是 env 的，关的时候不替它关（lifespan off）。"""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    while not server.started:
        assert t.is_alive()
        time.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    t.join(10)


@pytest.fixture()
def models():
    """本地模型和向量模型，真的 HTTP，随机端口。给出（地址，来过的路径，送去算向量的字）。这个地址背后是哪里没有声明：要问它的测试自己声明。"""
    local, seen, texts = FakeLocal(), [], []

    class Models(BaseHTTPRequestHandler):
        def answer(self, body: bytes) -> None:
            seen.append(self.path)
            if self.path == "/v1/embeddings":
                texts.extend(new := json.loads(body)["input"])
                r = httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0] * 8} for i in range(len(new))]})
            elif self.path == "/v1/models":
                r = httpx.Response(200, json=listing(VISION_MODEL))
            else:
                r = local.handle(httpx.Request(self.command, "http://x" + self.path, content=body))
            self.send_response(r.status_code)
            self.send_header("Content-Length", str(len(r.content)))
            self.end_headers()
            self.wfile.write(r.content)

        def do_GET(self) -> None:
            self.answer(b"")

        def do_POST(self) -> None:
            self.answer(self.rfile.read(int(self.headers["Content-Length"])))

        def log_message(self, *args) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Models)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1", seen, texts
    srv.shutdown()


def test_nothing_reaches_the_proxy(env, tmp_path, proxy, monkeypatch, models):
    """问一句（命令行 → 8090 → 向量模型、本地模型）、收一批、只读工具、App 那条路（8091）、看状态、保持加载：代理一个字都收不到。"""
    v1, seen, _ = models
    testdb.declare(DSN, v1, testdb.LAN)
    env.ctx.vision, env.ctx.embedder = Vision(v1, VISION_MODEL), OpenAICompatEmbedder(v1, "m")
    with env.pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "编的设备", "server")
        tokens = {s: auth.create_token(conn, dev, [s]) for s in ("read", "write", "chat")}
    with serving(env.http.app) as url:
        for k, v in (("URL", url), ("CHAT_TOKEN", tokens["chat"]), ("READ_TOKEN", tokens["read"])):
            monkeypatch.setenv(f"LOCAL_HELPER_{k}", v)
        assert Client(url, tokens["write"]).upload([note("n1", "编的：李小满的药在银杏路 7 号")])["new"] == 1
        with env.pool.connection() as conn:
            code, _ = auth.create_pair_code(conn, ["read"])
        c, _ = Client.pair(url, code, "编的", "server")
        assert c.status()
        env.project()
        assert cli.main(["ask", "李小满的药在哪"]) == 0
        assert env.scalar("SELECT payload->>'answer' FROM records WHERE kind = 'gateway.turn'") == "本机答的"
        made, ran, build = [], [], mcp_server.build

        async def about_me(server):
            async with MCP(server) as c:
                return await c.call_tool("about_me", {"q": "李小满"})

        def run(server) -> None:                   # 趁 main 的客户端还开着：run 一返回它就关了
            got = made[0].get("/v1/memory/facts", params={"q": "李小满"})
            ran.append((got.status_code, got.text, anyio.run(about_me, server)))
        monkeypatch.setattr(mcp_server, "build", lambda http: made.append(http) or build(http))
        monkeypatch.setattr(mcp_server.MCPServer, "run", run)
        monkeypatch.setattr(sys, "argv", ["local_helper.mcp_server"])      # 不然 main 读到的是 pytest 的参数
        mcp_server.main()
        [(code, text, told)] = ran
        assert code == 200 and not told.is_error and json.loads(told.content[0].text)["facts"] == json.loads(text)["facts"]
        assert made[0].is_closed
    env.ctx.vision.status()
    env.ctx.vision.ping()
    assert {"/v1/embeddings", "/v1/chat/completions", "/v1/status"} <= set(seen)
    lh = Lh(env, tmp_path, local_url=v1)
    lh.app.cloud = None
    n = len(seen)
    try:
        app = lh.client()
        assert follow(app.send(uid(), uid(), "李小满的药在哪"))["end"]["type"] == "done"
        assert "/v1/chat/completions" in seen[n:]
    finally:
        lh.stop()
    assert proxy.got == []


def test_an_undeclared_address_is_asked_nothing_with_or_without_the_proxy(env, proxy, monkeypatch, models):
    """没声明这个地址背后是哪里：同样收一批、投影、问一句、检索，向量模型、本地模型、代理一个请求都没收到。声明了，同一句就答了：拦下它的只是没声明。"""
    v1, seen, _ = models
    env.ctx.vision, env.ctx.embedder = Vision(v1, VISION_MODEL), OpenAICompatEmbedder(v1, "m")
    env.w.upload([note("n1", "编的：李小满的药在银杏路 7 号")])
    env.project()
    with env.pool.connection() as conn, conn.transaction():
        monkeypatch.setenv("LOCAL_HELPER_CHAT_TOKEN", auth.create_token(conn, auth.create_device(conn, "编的设备", "server"), ["chat"]))
    turn = lambda k: env.scalar(f"SELECT payload->>'{k}' FROM records WHERE kind = 'gateway.turn' ORDER BY seq DESC LIMIT 1")      # noqa: E731
    with serving(env.http.app) as url:
        monkeypatch.setenv("LOCAL_HELPER_URL", url)
        assert cli.main(["ask", "李小满的药在哪"]) == 1
        assert (turn("status"), turn("error_code"), turn("cloud_called")) == ("failed", "access_denied", "false")
        found = env.r.get("/v1/search", q="李小满", mode="auto")
        assert [h["ext_id"] for h in found["results"]] == ["n1"] and found["vector"]["status"] == "not_authorized"
        assert seen == [] and proxy.got == []
        testdb.declare(DSN, v1, testdb.LAN)
        assert cli.main(["ask", "李小满的药在哪"]) == 0 and turn("answer") == "本机答的"
    assert {"/v1/embeddings", "/v1/chat/completions"} <= set(seen) and proxy.got == []


# ───────────── 向量投影器：没获准的地址，连几维也不问 ─────────────

NOTES = "iphone:notes"


class Vectors:
    """向量投影器对着假的向量模型。每次 project 都像刚重启过：还不知道模型几维。"""

    def __init__(self, env, models):
        self.env, (self.v1, _, self.texts) = env, models
        for source, activity, party in ((ANY, COLLECT, HERE), (ANY, RETAIN, HERE), (ANY, ACCESS, ANY)):
            self.decide(activity, party=party, source=source)

    def decide(self, *activities: str, effect: str = ALLOW, party: str = testdb.LAN, source: str = NOTES) -> None:
        with self.env.pool.connection() as conn:
            for a in activities:
                authorization.decide(conn, source, a, party, effect)

    def project(self, embedder=None) -> list[str]:
        """投影一轮，返回这一轮送去算向量的字。"""
        n, self.env.ctx.embedder = len(self.texts), embedder or OpenAICompatEmbedder(self.v1, "m")
        self.env.project()
        return self.texts[n:]

    def kept(self) -> tuple:
        """（有向量的几篇，缓存里几段，还落后几条，为什么停下，几条投不出来）"""
        e = self.env
        p = next(p for p in e.r.status()["projections"] if p["name"] == "vectors")
        return (e.scalar("SELECT coalesce(string_agg(ext_id, ',' ORDER BY ext_id), '') FROM chunks WHERE embedding IS NOT NULL"),
                e.scalar("SELECT count(*) FROM embed_cache"), p["lag"], p["last_error"], p["errors"])

    def search(self) -> tuple:
        """（按意思找怎么样，找到哪几篇，其中按意思找到的）。找一次可能问一次模型：不算在 project 送的里面。"""
        got = self.env.r.get("/v1/search", q="编的", mode="auto")
        return (got["vector"]["status"], sorted(h["ext_id"] for h in got["results"]), sorted(h["ext_id"] for h in got["results"] if "vector" in h["matched"]))


@pytest.mark.unapproved
@pytest.mark.parametrize("declared, given", [(False, (ANALYZE, DISCLOSE)), (True, ()), (True, (ANALYZE,)), (True, (DISCLOSE,))])
def test_the_vector_projector_contacts_only_an_approved_address(env, models, declared, given):
    """没声明地址背后是哪里，或者两样授权少一样：向量模型一个请求都没收到，连问几维的那段固定的话也没有。不算出错，不落后，按关键词照样找得到。
    只补上少的，自己从头补齐：拦下它的就是少的那一样。"""
    v = Vectors(env, models)
    v.decide(*given)
    if declared:
        testdb.declare(DSN, v.v1, testdb.LAN)
    assert v.project() == [] and v.kept() == ("", 0, 0, None, 0)                       # 还什么都没收
    env.w.upload([note("n1", "编的一"), note("n2", "编的二")])
    assert v.project() == v.project() == [] and v.kept() == ("", 0, 0, None, 0)
    assert v.search() == ("not_authorized", ["n1", "n2"], []) and models[1] == []
    v.decide(*{ANALYZE, DISCLOSE} - {*given})
    if not declared:
        testdb.declare(DSN, v.v1, testdb.LAN)
    assert v.project() == [PROBE, "编的一", "编的二"] and v.kept() == ("n1,n2", 2, 0, None, 0)
    assert v.search() == ("ok", ["n1", "n2"], ["n1", "n2"])


@pytest.mark.unapproved
@pytest.mark.parametrize("change", [DENY, REVOKE, "declared elsewhere"])
def test_the_vector_projector_stops_when_withdrawn_and_catches_up_when_approved_again(env, models, change):
    """撤回以后重启：一个请求都没有，算过的连同缓存清掉，新收的不算，不卡住。再获准：从头补齐，撤回时收的也有。"""
    v = Vectors(env, models)
    testdb.declare(DSN, v.v1, testdb.LAN)
    v.decide(ANALYZE, DISCLOSE)
    env.w.upload([note("n1", "编的一")])
    assert v.project() == [PROBE, "编的一"] and v.kept() == ("n1", 1, 0, None, 0)
    if change == "declared elsewhere":
        testdb.declare(DSN, v.v1, testdb.CLOUD)
    else:
        v.decide(DISCLOSE, effect=change)
    env.w.upload([note("n2", "编的二")])
    assert v.project() == v.project() == [] and v.kept() == ("", 0, 0, None, 0)
    asked = len(models[1])
    assert v.search() == ("not_authorized", ["n1", "n2"], []) and len(models[1]) == asked
    if change == "declared elsewhere":
        testdb.declare(DSN, v.v1, testdb.LAN)
    else:
        v.decide(DISCLOSE)
    assert v.project() == [PROBE, "编的一", "编的二"] and v.kept() == ("n1,n2", 2, 0, None, 0)
    assert v.search() == ("ok", ["n1", "n2"], ["n1", "n2"])


@pytest.mark.unapproved
def test_an_approved_address_is_sent_only_the_approved_source(env, models):
    """获准的那个来源还什么都没收：问得出几维（地址获准了），别的来源的字一段都不送，也不卡住。"""
    v = Vectors(env, models)
    testdb.declare(DSN, v.v1, testdb.LAN)
    v.decide(ANALYZE, DISCLOSE)
    env.w.upload([{**note("x1", "编的，别处的"), "source": "other:notes"}])
    assert v.project() == [PROBE] and v.kept() == ("", 0, 0, None, 0)
    env.w.upload([note("n1", "编的一")])
    assert v.project() == [PROBE, "编的一"] and v.kept() == ("n1", 1, 0, None, 0)


@pytest.mark.unapproved
@pytest.mark.parametrize("cached", [False, True])
def test_a_refusal_while_the_model_is_asked_its_size_is_obeyed(env, models, cached):
    """正在问几维的时候撤回：照新的从头来。字一段都不送；以前算过、缓存里有的，也不照旧的授权写回去。"""
    v = Vectors(env, models)
    testdb.declare(DSN, v.v1, testdb.LAN)
    v.decide(ANALYZE, DISCLOSE)
    env.w.upload([note("n1", "编的一")])
    if cached:
        assert v.project() == [PROBE, "编的一"]
        with env.pool.connection() as conn:
            request_replay(conn, "vectors")
    e = OpenAICompatEmbedder(v.v1, "m")
    real = e._raw_embed

    def asking(texts):
        got = real(texts)
        v.decide(DISCLOSE, effect=REVOKE)
        return got
    e._raw_embed = asking
    assert v.project(e) == [PROBE] and v.kept() == ("", 0, 0, None, 0)


BAD, GOOD, NEIGHBOUR = "编的坏一", "编的二", "编的，别处的"
SPLIT = [[PROBE], [BAD, GOOD], [PROBE], [BAD], [PROBE], [BAD], [PROBE], [GOOD]]             # 问几维，然后整批不收：对半分开，剩它自己再送一次


def picky(v1: str, bad: int | None, during) -> tuple[OpenAICompatEmbedder, list[list[str]]]:
    """真的客户端，假的服务：带“坏”字的一批回 bad 这个状态码，None 是等到头也没答完。during(第几个)：请求到了、还没答的时候叫。返回（客户端，每次送了哪几段）。"""
    calls: list[list[str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        calls.append(texts)
        during(len(calls))
        if any("坏" in t for t in texts):
            if bad is None:
                raise httpx.ReadTimeout("慢", request=request)
            return httpx.Response(bad)
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0] * 8} for i in range(len(texts))]})
    return OpenAICompatEmbedder(v1, "m", transport=httpx.MockTransport(handle)), calls


@pytest.mark.unapproved
@pytest.mark.parametrize("bad, change, whole", [
    (400, REVOKE, SPLIT), (500, "declared elsewhere", SPLIT),
    (None, DENY, [[PROBE], [BAD, GOOD], [BAD], [PROBE[:len(BAD)]], [BAD], [GOOD]])])
def test_a_refusal_during_any_request_stops_every_later_one(env, models, bad, change, whole):
    """不收、出错、等到头的一批要分开再送，中间还送固定的话。在第几个请求途中撤回，就停在第几个：后面的字和固定的话都不发，问来的不留，不卡住。
    一直获准：照样分开送完，只有坏的那一段没有向量。"""
    v = Vectors(env, models)
    v.decide(ANALYZE, DISCLOSE)
    env.w.upload([note("n1", BAD), note("n2", GOOD)])

    def during(n: int) -> None:
        if n == stop and change == "declared elsewhere":
            testdb.declare(DSN, v.v1, testdb.CLOUD)
        elif n == stop:
            v.decide(DISCLOSE, effect=change)
    for stop in [*range(1, len(whole) + 1), None]:
        testdb.declare(DSN, v.v1, testdb.LAN)              # 上一次撤回的，再获准：从头来
        v.decide(DISCLOSE)
        e, calls = picky(v.v1, bad, during)
        for _ in range(4):                                 # 等到头的，一轮只等一次
            v.project(e)
        assert calls == whole[:stop] and v.kept() == (("", 0, 0, None, 0) if stop else ("n2", 1, 0, None, 1))


@pytest.mark.unapproved
def test_a_refusal_during_a_retry_leaves_the_approved_source_alone(env, models):
    """一批里有两个来源，整批不收的时候撤回一个：撤回的字一段都不再送，另一个来源照样有向量。再获准：补齐，算过的不再算。"""
    v = Vectors(env, models)
    testdb.declare(DSN, v.v1, testdb.LAN)
    for source in (NOTES, "other:notes"):
        v.decide(ANALYZE, DISCLOSE, source=source)
    env.w.upload([note("n1", BAD), note("n2", GOOD), {**note("x1", NEIGHBOUR), "source": "other:notes"}])
    e, calls = picky(v.v1, 400, lambda n: n == 2 and v.decide(DISCLOSE, effect=REVOKE))
    v.project(e)
    assert calls == [[PROBE], [BAD, GOOD, NEIGHBOUR], [NEIGHBOUR]] and v.kept() == ("x1", 1, 0, None, 0)
    v.decide(DISCLOSE)
    v.project(e)
    assert calls[3:] == SPLIT[1:] and v.kept() == ("n2,x1", 2, 0, None, 1)


@pytest.mark.unapproved
def test_the_entrance_warms_only_an_approved_address(env, tmp_path, models):
    """App 一打开就给向量模型热身。没声明地址背后是哪里、两样授权少一样、撤回了：那句固定的话也不送；获准了才送。每次都收尾，下一次打开重新看。"""
    v = Vectors(env, models)
    env.embedder = OpenAICompatEmbedder(v.v1, "m")
    lh = Lh(env, tmp_path)

    def opened() -> list[str]:
        """打开一次 App，返回热身送了什么。"""
        lh.wait(lambda: not lh.app.warming)
        n = len(v.texts)
        app.hello()
        lh.wait(lambda: not lh.app.warming)
        return v.texts[n:]
    try:
        app = lh.client()
        assert opened() == []
        v.decide(ANALYZE, DISCLOSE)
        assert opened() == [] and models[1] == []                       # 只差声明
        testdb.declare(DSN, v.v1, testdb.LAN)
        assert opened() == opened() == ["你好"]
        for activity, effect in ((ANALYZE, REVOKE), (DISCLOSE, REVOKE), (DISCLOSE, DENY)):
            v.decide(activity, effect=effect)
            assert opened() == []
            v.decide(activity)
            assert opened() == ["你好"]
        testdb.declare(DSN, v.v1, testdb.CLOUD)
        assert opened() == []
    finally:
        lh.stop()
    assert models[1] == ["/v1/embeddings"] * 5


def test_the_cloud_is_https_and_may_use_the_proxy(proxy):
    """云端：不是 https 不发，连得上也不发；https 的照系统的代理走，代理只看到连哪台。这台 Mac 上的假云端直连。"""
    for url in ("http://generativelanguage.googleapis.com/v1", "http://192.168.1.50:8000/v1", "http://127.0.0.1.example.com/v1",
                "http://localhost@example.com/v1", "ftp://127.0.0.1/v1", "127.0.0.1:9/v1", ""):
        with pytest.raises(ValueError, match="要是 https"):
            Cloud(url, "m", "k")
    ask = [{"role": "user", "content": "编的一句"}]
    with pytest.raises(Exception, match="连不上云端"):
        list(Cloud("http://127.0.0.1:9/v1", "m", "k").stream(ask, {}, {}))
    assert proxy.got == []
    with pytest.raises(Exception, match="连不上云端"):
        list(Cloud("https://cloud.example/v1", "m", "k").stream(ask, {}, {}))
    assert proxy.got and proxy.got[0].startswith(b"CONNECT cloud.example:443 ") and "编的".encode() not in proxy.got[0]
