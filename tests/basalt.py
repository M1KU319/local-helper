"""假的 Basalt（Windows 上的本地模型服务，docs/模型接口.md）：一个真的 HTTP 服务，上面两个型号，照真的那样做：
  · 一次只加载一个；请求里写的是另一个，自己换过去，要等一阵。一次只跑一个请求，别的排队。
  · 流式：等的时候（排队、加载）隔一会儿一行 keep-alive；最后一块带 token 数，再一行 [DONE]。
  · 提示加上 max_tokens 超过上下文：400，不会偷偷截短。没有的型号：404。
  · 思考也算在 max_tokens 里：mistral-5-nano 关不掉思考，只给回答留的那几个 token，就一个字都没写出来。
一个字算一个 token，一张图算 1,000 个。
每个请求写的是哪个型号都记着（named），什么路径、收不收都记。

  python tests/basalt.py 18080      顶在真的服务的位置上，让装好的常驻服务先起一次：什么请求都收下，记下几点、哪个型号（不记内容），一直回
                                    keep-alive，不答。没人写得出东西，也没人算它断了。起它以前先停 local-helper.model-relay（那个口归它）；
                                    Ctrl-C 停，停以前先停常驻服务：断在半截的请求算模型断了
"""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass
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


@dataclass
class Named:
    """来过的一个请求。model：里面写的型号，看状态、看型号的没写。"""
    path: str
    model: str | None
    raw: bytes


@dataclass
class Call:
    """回答是叫一个工具（Qwen Code 问的时候）。"""
    name: str
    args: dict


class Basalt(ThreadingHTTPServer):
    """answer(型号, 请求)：回答的对象；没给 Schema 的（Qwen Code）是一句话，或者 Call。loads：先后加载了哪几个；asked：答过的请求；
    named：来过的每一个请求。past：假装上一个请求过去了几秒。answering 清掉：收下的请求一直等着，每 beat 秒一行 keep-alive，set 了再答。
    refuse：什么都不答，回这个状态码。missing：列表里没有的型号。"""
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, answer, loaded: str | None = None, load_s: float = 0.0, beat: float = 0.02, port: int = 0):
        super().__init__(("127.0.0.1", port), Handler)
        self.answer, self.loaded, self.load_s, self.beat = answer, loaded, load_s, beat
        self.loads: list[str] = []
        self.asked: list[dict] = []
        self.swap: dict | None = None
        self.last = self.past = 0.0
        self.queued = self.running = 0
        self.named: list[Named] = []
        self.heard = lambda n: None             # 来一个请求叫一次
        self.answering = threading.Event()
        self.answering.set()
        self.refuse: int | None = None
        self.missing: tuple[str, ...] = ()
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

    def note(self, raw: bytes = b"") -> dict:
        """记下这个请求，返回它的正文。"""
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        self.server.named.append(Named(self.path, body.get("model"), raw))
        self.server.heard(self.server.named[-1])
        return body

    def do_GET(self) -> None:
        s = self.server
        self.note()
        if s.refuse:
            return self.refuse(s.refuse, "refused")
        have = listing(s.loaded)
        have["data"] = [m for m in have["data"] if m["id"] not in s.missing]
        answers = {"/v1/status": s.status(), "/v1/models": have, "/health": {"status": "ok"}}
        self.send(200, answers[self.path]) if self.path in answers else self.refuse(404, f"not found: {self.path}")

    def do_POST(self) -> None:
        s, body = self.server, self.note(self.rfile.read(int(self.headers["content-length"])))
        if s.refuse:
            return self.refuse(s.refuse, "refused")
        if self.path == "/tokenize":
            return self.send(200, {"tokens": list(range(len(body["content"])))})
        if self.path != "/v1/chat/completions":
            return self.refuse(404, f"not found: {self.path}")
        if body["model"] not in MODELS or body["model"] in s.missing:
            return self.refuse(404, f"model_not_found: {body['model']}")
        context = MODELS[body["model"]][0]
        size = len(text_of(body)) + 1000 * sum(c.get("type") == "image_url" for c in parts(body))
        most = body.setdefault("max_tokens", context - size)
        if size + most > context:
            return self.refuse(400, f"request exceeds the context window: prompt ({size} tokens) + max tokens ({most}) exceeds the"
                                    f" context ({context}); requests are never truncated")
        try:
            if body.get("stream"):
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.chunk({"role": "assistant", "content": ""})
            if s.mute:
                time.sleep(30)
            self.run(s, body, size)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def chunk(self, delta: dict, finish: str | None = None, **more) -> None:
        self.wfile.write(f"data: {json.dumps({'created': int(self.server.last), 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}], **more})}\n\n".encode())

    def run(self, s: Basalt, body: dict, size: int) -> None:
        alive = lambda: body.get("stream") and self.wfile.write(b": keep-alive\n\n")      # noqa: E731 —— 不是流式的，答完以前什么都不来
        with s.free:
            s.queued += 1
            try:
                while s.running:
                    alive()
                    s.free.wait(s.beat)
                s.running = 1
            finally:                                      # 排着队的断开了：不再算它
                s.queued -= 1
        try:
            s.last, s.past = time.time(), 0.0
            while not s.answering.wait(s.beat):
                alive()
            if s.loaded != body["model"]:
                s.swap = {"from": s.loaded, "to": body["model"], "phase": "loading", "elapsed_s": 0.0, "waiting": 1}
                until = time.monotonic() + s.load_s
                while time.monotonic() < until:
                    alive()
                    time.sleep(s.beat)
                s.loaded, s.swap = body["model"], None
                s.loads.append(body["model"])
            s.asked.append(body)
            self.write(s.answer(body["model"], body), body, size)
        finally:
            with s.free:
                s.running = 0
                s.free.notify_all()

    def write(self, ans, body: dict, size: int) -> None:
        efforts = MODELS[body["model"]][1]
        effort = body.get("reasoning_effort", "high")
        thought = THINKS[effort if effort in efforts else min(efforts, key=THINKS.get)]           # 关不掉的，写 none 也想
        said = "" if isinstance(ans, Call) else ans if isinstance(ans, str) else json.dumps(ans, ensure_ascii=False)
        fits = said[:max(0, body["max_tokens"] - thought)]
        end = "tool_calls" if isinstance(ans, Call) else "stop" if fits == said else "length"
        calls = [{"index": 0, "id": f"call_{len(self.server.asked)}", "type": "function",
                  "function": {"name": ans.name, "arguments": json.dumps(ans.args, ensure_ascii=False)}}] if isinstance(ans, Call) else []
        usage = {"prompt_tokens": size, "completion_tokens": thought + len(fits), "total_tokens": size + thought + len(fits)}
        if not body.get("stream"):
            return self.send(200, {"model": body["model"], "choices": [{"index": 0, "finish_reason": end, "message": {
                "role": "assistant", "content": fits, **({"tool_calls": calls} if calls else {})}}], "usage": usage})
        self.chunk({"reasoning_content": "想" * min(thought, body["max_tokens"])})
        for i in range(0, len(fits), 7):
            self.chunk({"content": fits[i:i + 7]})
        if calls:
            self.chunk({"tool_calls": calls})
        self.chunk({}, end)
        self.wfile.write(f"data: {json.dumps({'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n".encode())


def hold(port: int) -> None:
    """见文件开头。"""
    s = Basalt(None, loaded=MISTRAL, beat=5.0, port=port)
    s.answering.clear()
    s.heard = lambda n: n.raw and print(f"{time.strftime('%H:%M:%S')}  {n.path}  {n.model or '没写型号'}", flush=True)
    print(f"在 {s.url} 上收着，不答。Ctrl-C 停", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        asked = [n.model for n in s.named if n.raw]
        print("一共收了：" + ("、".join(f"{m or '没写型号'} {asked.count(m)} 个" for m in dict.fromkeys(asked)) or "没有要模型答的请求"))


if __name__ == "__main__":
    hold(int(sys.argv[1]))
