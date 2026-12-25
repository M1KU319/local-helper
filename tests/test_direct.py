"""发给本机、局域网的明文不经过代理：系统开着代理（VPN、Clash）时，httpx 默认连 127.0.0.1 也走它。
一项查源码里每一处造客户端的地方，一项起一个真的假代理、设好代理的环境变量，把各条路都走一遍。话全是编的。"""

from __future__ import annotations

import ast
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn
from conftest import VISION_MODEL, note
from test_secretary import FakeLocal, Lh, follow, uid

from local_helper import auth, cli, mcp_server
from local_helper.client import Client
from local_helper.cloud import Cloud
from local_helper.embedder import OpenAICompatEmbedder
from local_helper.vision import Vision

ROOT = Path(__file__).resolve().parent.parent
# 只有这两处连外面，走 TLS，照系统的代理走。别处（包括以后新加的）一律直连
OUTSIDE = {"local_helper/cloud.py", "local_helper/secretary/push.py"}
MAKES = {"Client", "AsyncClient", "get", "options", "head", "post", "put", "patch", "delete", "request", "stream"}
OTHER = {"requests", "aiohttp", "urllib3", "websockets", "websocket", "http.client", "urllib.request"}   # 别的能联网的库：要用先想好代理
THOUGHT = {("scripts/errand_stage.py", "http.client")}          # 它从来不看代理，连上就是直连；转一道的时候要盯着两头的套接字，哪头先断，httpx 拿不到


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


def test_nothing_reaches_the_proxy(env, tmp_path, proxy, monkeypatch):
    """问一句（命令行 → 8090 → 向量模型、本地模型）、收一批、只读工具、App 那条路（8091）、看状态、保持加载：代理一个字都收不到。"""
    local, seen = FakeLocal(), []

    class Models(BaseHTTPRequestHandler):
        """本地模型和向量模型，真的 HTTP。"""

        def answer(self, body: bytes) -> None:
            seen.append(self.path)
            if self.path == "/v1/embeddings":
                n = len(json.loads(body)["input"])
                r = httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0] * 8} for i in range(n)]})
            elif self.path == "/v1/chat/completions" and "response_format" not in json.loads(body):      # 保持加载（ping）
                r = httpx.Response(200, json={})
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
    v1 = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    env.ctx.vision, env.ctx.embedder = Vision(v1, VISION_MODEL), OpenAICompatEmbedder(v1, "m")
    with env.pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "编的设备", "server")
        tokens = {s: auth.create_token(conn, dev, [s]) for s in ("read", "write", "chat")}
    try:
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
            monkeypatch.setattr(mcp_server.MCPServer, "run", lambda self: ran.append(self))
            made, ran, build = [], [], mcp_server.build
            monkeypatch.setattr(mcp_server, "build", lambda http: made.append(http) or build(http))
            mcp_server.main()
            assert ran and made[0].get("/v1/memory/facts", params={"q": "李小满"}).status_code == 200
        env.ctx.vision.status()
        env.ctx.vision.ping()
        assert {"/v1/embeddings", "/v1/chat/completions", "/v1/status"} <= set(seen)
        lh = Lh(env, tmp_path, local_url=v1)
        lh.app.cloud = None
        try:
            app = lh.client()
            assert follow(app.send(uid(), uid(), "李小满的药在哪"))["end"]["type"] == "done"
        finally:
            lh.stop()
    finally:
        srv.shutdown()
    assert proxy.got == []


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
