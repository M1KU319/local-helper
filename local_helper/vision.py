"""本地模型：局域网 Windows 上的 Qwen（OpenAI 格式，能看图），由 Basalt 跑：加载、换型号、排队都归它管。

接口见 docs/模型接口.md。这里只包一层 HTTP；什么时候调由 projections/worker.py 定。
  · status()：GET /v1/status。不加载模型。ready(status)：加载着的是不是我们用的型号。
  · load()：POST /v1/load，加载我们用的型号；加载着别的型号时换过去。
  · ask(content, schema=…)：POST /v1/chat/completions，temperature 0.2，出一个 JSON 对象。每次都带 JSON Schema：输出按它的
    语法约束，字段、次序、类型、可选值都只能照它写，所以拿到的回答不再查形状，只查意思；到了 max_tokens 会断在半截（BadAnswer）。
    think 是思考档位（none、low、high、xhigh）：默认 none；量下来不思考会判错的那几步用 low，每次多花约 1 秒。
    给 abort（abort.py）：点停止时马上断开。
  · stream(content, schema=…)：同一个请求，边写边出（只有秘书在本机答用，gateway.py）。读半截的 JSON 用 pydantic 自带的 from_json。
  · ping()：极小的聊天请求（1 个 token），让模型别因为空闲被卸载；没加载时它会先加载。
  · asking(vision, call)：后台为一件事问，没问成的分清是模型断了，还是这一件的事。
发出去的是原文、截图：直连，不看系统和环境变量里的代理（trust_env=False；httpx 默认连 127.0.0.1 也走代理）。
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Iterator, TypeVar

import httpx
from pydantic_core import from_json

from .abort import Abort
from .client import lines, storable
from .config import Settings

T = TypeVar("T")

THINK_TOKENS = 8192         # 开思考时多给的 token：max_tokens 把思考也算在内


class ModelError(Exception):
    """问模型没问成。话里不抄模型答的、服务回的原文：里面可能有屏幕上的字、真名，写进错误列、状态、日志，彻底删除（erase.py）清不到。
    原文在 answer 上，只给 scripts/ 里的评测看（shown）。看状态、加载、ping 的请求里没有他的内容，服务回的照写。"""

    def __init__(self, what: str, answer: str | None = None):
        super().__init__(what)
        self.answer = answer

    def shown(self) -> str:
        """连着原文头上的一段：只给评测打印，话都是编的。"""
        return f"{self}：{self.answer[:300]}" if self.answer else str(self)


class ModelUnavailable(ModelError):
    """连不上、服务出错：后台活过一会儿再试。"""


class BadAnswer(ModelError):
    """这一次的回答不能用（断在半截，或意思上不对）：记下来，跳过。"""


class Rejected(BadAnswer):
    """模型不收这一个请求（太长、格式不对），或者说收了、回来的里面没有回答。多半是这一个请求的错，再问别的照样能答；服务换了参数、什么都不收，也是这个：拿 ping 分。"""


class Vision:
    def __init__(self, url: str, model: str, *, key: str | None = None,
                 transport: httpx.BaseTransport | None = None):
        if not model:
            raise ValueError("配了 LOCAL_HELPER_VISION_URL 就要配 LOCAL_HELPER_VISION_MODEL")
        self.url = url.rstrip("/")                 # OpenAI 格式的根，…/v1
        self.model = model
        headers = {"Connection": "close", **({"Authorization": f"Bearer {key}"} if key else {})}   # 每个请求新连接：abort.py
        self._http = httpx.Client(headers=headers, transport=transport, timeout=httpx.Timeout(10.0, connect=5.0), trust_env=False)

    def _post(self, url: str, timeout: float, abort: Abort | None = None, **kw) -> httpx.Response:
        try:
            return self._http.post(url, timeout=httpx.Timeout(timeout, connect=5.0),
                                   extensions={"trace": abort.trace()} if abort else None, **kw)
        except httpx.HTTPError as e:
            raise self._down(e) from e

    def _down(self, e: httpx.HTTPError) -> ModelUnavailable:
        return ModelUnavailable(f"连不上模型 {self.url}：{type(e).__name__} {e}")

    def status(self) -> dict:
        try:
            r = self._http.get(f"{self.url}/status")
        except httpx.HTTPError as e:
            raise self._down(e) from e
        if r.status_code != 200:
            raise ModelUnavailable(f"/v1/status 返回 {r.status_code}：{r.text[:300]}")
        return r.json()

    def ready(self, status: dict) -> bool:
        """加载着的是不是我们用的型号。没加载时 status 的 model 写的是默认的那个，所以先看 loaded。"""
        return status["loaded"] and status["model"] == self.model

    def load(self) -> None:
        """加载我们用的型号（加载着别的型号时换过去），加载完才返回（冷加载约 112 秒）。"""
        r = self._post(f"{self.url}/load", 300, json={"model": self.model})
        if r.status_code != 200:
            raise ModelUnavailable(f"/v1/load 返回 {r.status_code}：{r.text[:300]}")

    def ping(self) -> None:
        """极小的请求，写法和 ask 的一样（只要一个 token）。两处用它：隔一阵发一个，模型就不会因为空闲被卸载（秘书网关要它随时能答）；
        一个请求被拒、报错了，拿它分是那个请求的事，还是服务的事（换了参数，什么都不收）。没答成：ModelUnavailable。"""
        r = self._post(f"{self.url}/chat/completions", 300, json=self._body([{"type": "text", "text": "1"}], 1, schema(answer=STRING), "none"))
        if r.status_code != 200:
            raise ModelUnavailable(f"极小的请求返回 {r.status_code}：{r.text[:300]}")
        try:
            _said(r)
        except Rejected as e:
            raise ModelUnavailable(f"极小的请求也没问成：{e}", e.answer) from e

    def _body(self, content: list[dict], max_tokens: int, schema: dict, think: str) -> dict:
        return {"model": self.model, "messages": [{"role": "user", "content": content}],
                "temperature": 0.2, "max_tokens": max_tokens + (0 if think == "none" else THINK_TOKENS), "reasoning_effort": think,
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}}

    def ask(self, content: list[dict], max_tokens: int = 1024, abort: Abort | None = None, *, schema: dict,
            think: str = "none") -> tuple[dict, dict | None, float]:
        """返回（回答的 JSON 对象，模型报的 token 数，用了几秒）。max_tokens 是给回答的，思考的另加。"""
        t0 = time.monotonic()
        r = self._post(f"{self.url}/chat/completions", 300, abort, json=self._body(content, max_tokens, schema, think))
        took = time.monotonic() - t0
        _ok(r)
        text, usage = _said(r)
        return _parsed(text), usage, took

    def stream(self, content: list[dict], max_tokens: int, usage: dict, abort: Abort | None = None, *, schema: dict,
               think: str = "none") -> Iterator[dict]:
        """和 ask 一样问，边写边出：每来一块，吐一次写到这里的对象（最后那个字符串可以是半截；转义切在中间的，那一个字先不算）；
        最后吐的是写完的，和 ask 返回的一样。模型报的 token 数写进 usage。中途断线、断在半截：照 ask 那样报错。"""
        body = {**self._body(content, max_tokens, schema, think), "stream": True, "stream_options": {"include_usage": True}}
        text = ""
        try:
            with self._http.stream("POST", f"{self.url}/chat/completions", json=body, timeout=httpx.Timeout(300, connect=5.0),
                                   extensions={"trace": abort.trace()} if abort else None) as r:
                _ok(r)
                for line in lines(r):
                    if line == "data: [DONE]":
                        break
                    if not line.startswith("data: "):            # 空行；还没轮到、还在读提示时的 ": keep-alive"
                        continue
                    try:
                        chunk = json.loads(line[6:])
                        piece = "" if "error" in chunk else "".join(c["delta"].get("content") or "" for c in chunk["choices"])
                    except (ValueError, KeyError, TypeError, AttributeError) as e:       # 断在一行中间，或者中间坏了一块：少了字，不能当写完的
                        raise ModelUnavailable(f"模型 {self.url} 答到一半断了") from e
                    if "error" in chunk:
                        raise ModelUnavailable("模型答到一半报错", json.dumps(chunk["error"], ensure_ascii=False))
                    usage.update(chunk.get("usage") or {})
                    if piece:
                        text += piece
                        if text.strip():                         # 开头可以先来几个空白
                            yield _parsed(text, lambda x: from_json(x, allow_partial="trailing-strings"))
                else:                                            # 流里不写总长：断了线看着和正常结束一样，只差最后这一行
                    raise ModelUnavailable(f"模型 {self.url} 答到一半断了")
        except httpx.HTTPError as e:
            raise self._down(e) from e
        yield _parsed(text)


def _ok(r: httpx.Response) -> None:
    """不是 200 的分两种：服务那边的（5xx，忙：409、429，等太久：408，钥匙、地址、型号不对：401、403、404——换哪个请求都一样）是连不上；
    别的 4xx 是这一个请求的错。"""
    if r.status_code != 200:
        down = r.status_code >= 500 or r.status_code in (401, 403, 404, 408, 409, 429)
        raise (ModelUnavailable if down else Rejected)(f"模型返回 {r.status_code}", r.read().decode(errors="replace"))


def _said(r: httpx.Response) -> tuple[str | None, dict | None]:
    """200 的回答：（写的字，用了多少 token）。不是那个样子的（没有 choices、不是 JSON）：Rejected，拿 ping 分是这一个请求的事，还是服务的事。"""
    try:
        data = r.json()
        text = data["choices"][0]["message"]["content"]
        if not isinstance(text, str | None):
            raise TypeError
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise Rejected("模型返回 200，里面没有回答", r.text) from e
    return text, data.get("usage")


def _parsed(text: str | None, read: Callable[[str], Any] = json.loads) -> dict:
    """回答的字 → JSON 对象。没有字（思考把 token 用完了，content 是 null）、不是 JSON、不是对象：BadAnswer。
    数据库存不下的字（NUL、落单的代理项）在这里换掉（storable）：不然写的时候才出错，这一件一直做不完。"""
    text = storable(text or "")
    try:
        ans = read(text)
    except ValueError as e:
        raise BadAnswer(f"回答不是 JSON（{len(text)} 字）" if text else "回答是空的", text) from e
    if not isinstance(ans, dict):
        raise BadAnswer(f"回答不是 JSON 对象（{len(text)} 字）", text)
    return storable(ans)


def asking(vision, call: Callable[[], T], tries: int = 1) -> T:
    """后台为一件事问模型（call）。连不上、报错、不收：先发那个极小的请求（ping）。它也不成，是模型断了，或者换了参数什么都不收：抛
    ModelUnavailable，不算在这一件上。它成了，是这一件的事：抛 Rejected（报错的先当场再问，一共 tries 次）。"""
    for left in range(tries - 1, -1, -1):
        try:
            return call()
        except Rejected:
            vision.ping()
            raise
        except ModelUnavailable as e:
            vision.ping()
            if not left:
                raise Rejected(str(e), e.answer) from e


STRING, STRINGS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}


def schema(**props) -> dict:
    """给 ask(schema=…) 用的一个对象：这些字段都要有，照这个次序写，不许多别的。"""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def make_vision(s: Settings) -> Vision | None:
    if not s.vision_url:
        return None
    return Vision(s.vision_url, s.vision_model, key=s.vision_key)
