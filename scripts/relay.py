"""评测和本机模型之间的一道转发：量的时候每个请求都从这里过。只听本机的一个口，不看代理，直连。

  relay(到哪, change=…, seen=…)   起一道，返回换成从这里过的地址（http://127.0.0.1:口/原来的路径）
    change(请求)          要改请求的在这里改（models_eval.py：关不掉思考的模型，多给思考的 token）
    seen(请求, 回答, 秒)  答完一个叫一次，秒是从发出去到答完。边写边出的，回答只有带着 timings（模型自己算了多久）的那一段；没答完就断了的不叫

来一块转一块，边写边出的照样边写边出。那边等不及先断了，这边也断：模型就不再替它算。
"""
from __future__ import annotations

import http.client
import json
import select
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def relay(to: str, change: Callable[[dict], dict] = lambda body: body, seen: Callable[[dict, dict, float], None] = lambda sent, got, took: None) -> str:
    at = urlsplit(to)

    class Pass(BaseHTTPRequestHandler):
        def go(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            sent, t0 = change(json.loads(raw)) if raw else {}, time.monotonic()
            up = http.client.HTTPConnection(at.hostname, at.port)
            up.request(self.command, self.path, json.dumps(sent, ensure_ascii=False).encode() if raw else None,
                       {k: v for k, v in self.headers.items() if k in ("Authorization", "Content-Type")})
            if self.connection in select.select([up.sock, self.connection], [], [])[0]:      # 一次只问一个：还没回它就有动静，是它断了
                return up.close()
            r, got = up.getresponse(), b""
            self.send_response(r.status)
            self.send_header("Content-Type", r.headers["Content-Type"])
            self.end_headers()
            answers = self.command == "POST" and r.status == 200
            try:
                while part := r.read1(1 << 16):
                    got += part if answers else b""
                    self.wfile.write(part)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return up.close()
            if answers:
                parts = [x[6:] for x in got.splitlines() if x.startswith(b"data: {") and b'"timings"' in x] if sent.get("stream") else [got]
                seen(sent, json.loads(parts[-1]) if parts else {}, time.monotonic() - t0)
        do_GET = do_POST = go

        def log_message(self, *a) -> None:
            pass

    s = ThreadingHTTPServer(("127.0.0.1", 0), Pass)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_port}{at.path}"
