"""假的 Basalt（Windows 上的本地模型服务，docs/模型接口.md）：一个真的 HTTP 服务，上面两个型号，照真的那样做：
  · 一次只加载一个；请求里写的是另一个，自己换过去，要等一阵。一次只跑一个请求，别的排队。
  · 流式：等的时候（排队、加载）隔一会儿一行 keep-alive；最后一块带 token 数，再一行 [DONE]。
  · 提示加上 max_tokens 超过上下文：400，不会偷偷截短。没有的型号：404。
  · 思考也算在 max_tokens 里：mistral-5-nano 关不掉思考，只给回答留的那几个 token，就一个字都没写出来。
一个字算一个 token，一张图算 1,000 个。
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

QWEN, MISTRAL = "qwen4-35b-a3b", "mistral-5-nano"
MODELS = {QWEN: (524_288, ["xhigh", "high", "low", "none"]), MISTRAL: (65_536, ["max", "high", "low"])}
THINKS = {"none": 0, "low": 60, "high": 400, "xhigh": 600, "max": 800}          # 每一档想多少 token


def listing(loaded: str | None = None, *more: str) -> dict:
    """GET /v1/models。more：别的型号，能做什么和 QWEN 一样。"""
    return {"object": "list", "data": [
        {"id": name, "status": {"value": "loaded" if name == loaded else "unloaded"}, "context_length": context,
         "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
         "reasoning": {"supported_efforts": efforts, "default_effort": "high"}} for name, (context, efforts) in {**MODELS, **dict.fromkeys(more, MODELS[QWEN])}.items()]}


def status(model: str, loaded: bool = True, swap: dict | None = None, busy: int = 0, queued: int = 0, last: float = 0.0, now: float | None = None) -> dict:
    """GET /v1/status。"""
    return {"service": "basalt", "model": model, "loaded": loaded and not swap, "loading": bool(swap), "swap": swap, "started": 0,
            "uptime_s": time.time() if now is None else now, "activity": {"requests": 0, "in_flight": busy, "last_request_at": last},
            "concurrency": {"serving": 1, "running": busy, "queued": queued}}


def parts(body: dict) -> list[dict]:
    return [c for m in body["messages"] for c in (m["content"] if isinstance(m["content"], list) else [{"text": m["content"] or ""}])]


def text_of(body: dict) -> str:
    return "\n".join(c.get("text", "") for c in parts(body))


class Basalt(ThreadingHTTPServer):
    """answer(型号, 请求)：回答的对象。loads：先后加载了哪几个；asked：答过的请求。past：假装上一个请求过去了几秒。"""
    daemon_threads = True

    def __init__(self, answer, loaded: str | None = None, load_s: float = 0.0, beat: float = 0.02):
        super().__init__(("127.0.0.1", 0), Handler)
        self.answer, self.loaded, self.load_s, self.beat = answer, loaded, load_s, beat
        self.loads: list[str] = []
        self.asked: list[dict] = []
        self.swap: dict | None = None
        self.last = self.past = 0.0
        self.queued = self.running = 0
        self.mute = False                       # 收了请求，什么都不回
        self.free = threading.Condition()
        self.url = f"http://127.0.0.1:{self.server_address[1]}/v1"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def status(self) -> dict:
        return status((self.swap or {}).get("to") or self.loaded or QWEN, self.loaded is not None, self.swap, self.running, self.queued, self.last,
                      time.time() + self.past)


class Handler(BaseHTTPRequestHandler):
    server: Basalt

    def log_message(self, *a) -> None:
        pass

    def send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def refuse(self, status: int, message: str) -> None:
        self.send(status, {"error": {"type": "invalid_request_error", "message": message}})

    def do_GET(self) -> None:
        s = self.server
        self.send(200, s.status() if self.path == "/v1/status" else listing(s.loaded))

    def do_POST(self) -> None:
        s, body = self.server, json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.path == "/tokenize":
            return self.send(200, {"tokens": list(range(len(body["content"])))})
        assert self.path == "/v1/chat/completions" and body["stream"], self.path
        if body["model"] not in MODELS:
            return self.refuse(404, f"model_not_found: {body['model']}")
        context, efforts = MODELS[body["model"]]
        size = len(text_of(body)) + 1000 * sum(c.get("type") == "image_url" for c in parts(body))
        if size + body["max_tokens"] > context:
            return self.refuse(400, f"request exceeds the context window: prompt ({size} tokens) + max tokens ({body['max_tokens']}) exceeds the"
                                    f" context ({context}); requests are never truncated")
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        try:
            self.chunk({"role": "assistant", "content": ""})
            if s.mute:
                time.sleep(30)
            self.run(s, body, size)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def chunk(self, delta: dict, finish: str | None = None, **more) -> None:
        self.wfile.write(f"data: {json.dumps({'created': int(self.server.last), 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}], **more})}\n\n".encode())

    def run(self, s: Basalt, body: dict, size: int) -> None:
        with s.free:
            s.queued += 1
            while s.running:
                self.wfile.write(b": keep-alive\n\n")
                s.free.wait(s.beat)
            s.queued, s.running = s.queued - 1, 1
        try:
            s.last, s.past = time.time(), 0.0
            if s.loaded != body["model"]:
                s.swap = {"from": s.loaded, "to": body["model"], "phase": "loading", "elapsed_s": 0.0, "waiting": 1}
                until = time.monotonic() + s.load_s
                while time.monotonic() < until:
                    self.wfile.write(b": keep-alive\n\n")
                    time.sleep(s.beat)
                s.loaded, s.swap = body["model"], None
                s.loads.append(body["model"])
            s.asked.append(body)
            efforts = MODELS[body["model"]][1]
            effort = body.get("reasoning_effort", "high")
            thought = THINKS[effort if effort in efforts else min(efforts, key=THINKS.get)]       # 关不掉的，写 none 也想
            said = json.dumps(s.answer(body["model"], body), ensure_ascii=False)
            fits = said[:max(0, body["max_tokens"] - thought)]
            self.chunk({"reasoning_content": "想" * min(thought, body["max_tokens"])})
            for i in range(0, len(fits), 7):
                self.chunk({"content": fits[i:i + 7]})
            self.chunk({}, "stop" if fits == said else "length")
            self.wfile.write(f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': size, 'completion_tokens': thought + len(fits)}})}\n\ndata: [DONE]\n\n".encode())
        finally:
            with s.free:
                s.running = 0
                s.free.notify_all()
