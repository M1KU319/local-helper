"""本地模型：局域网 Windows 上的 Qwen（OpenAI 格式，能看图），由 Basalt 跑：加载、换型号、排队都归它管。

接口见 docs/模型接口.md。这里只包一层 HTTP；什么时候调由 projections/worker.py 定。
  · status()：GET /v1/status。不加载模型。ready(status)：加载着的是不是我们用的型号。
  · load()：POST /v1/load，加载我们用的型号；加载着别的型号时换过去。
  · ask(content, schema=…)：POST /v1/chat/completions，temperature 0.2，出一个 JSON 对象。每次都带 JSON Schema：输出按它的
    语法约束，字段、次序、类型、可选值都只能照它写，所以拿到的回答不再查形状，只查意思；到了 max_tokens 会断在半截（BadAnswer）。
    think 是思考档位（none、low、high、xhigh）：默认 none；量下来不思考会判错的那几步用 low，每次多花约 1 秒。
    给 abort（abort.py）：点停止时马上断开。
  · ping()：极小的聊天请求（1 个 token），让模型别因为空闲被卸载；没加载时它会先加载。
"""

from __future__ import annotations

import json
import time

import httpx

from .abort import Abort
from .config import Settings


THINK_TOKENS = 8192         # 开思考时多给的 token：max_tokens 把思考也算在内


class ModelUnavailable(Exception):
    """连不上、服务出错：后台活过一会儿再试。"""


class BadAnswer(Exception):
    """这一次的回答不能用（断在半截，或意思上不对）：记下来，跳过。"""


class Vision:
    def __init__(self, url: str, model: str, *, key: str | None = None,
                 transport: httpx.BaseTransport | None = None):
        if not model:
            raise ValueError("配了 LOCAL_HELPER_VISION_URL 就要配 LOCAL_HELPER_VISION_MODEL")
        self.url = url.rstrip("/")                 # OpenAI 格式的根，…/v1
        self.model = model
        headers = {"Connection": "close", **({"Authorization": f"Bearer {key}"} if key else {})}   # 每个请求新连接：abort.py
        self._http = httpx.Client(headers=headers, transport=transport, timeout=httpx.Timeout(10.0, connect=5.0))

    def _post(self, url: str, timeout: float, abort: Abort | None = None, **kw) -> httpx.Response:
        try:
            return self._http.post(url, timeout=httpx.Timeout(timeout, connect=5.0),
                                   extensions={"trace": abort.trace()} if abort else None, **kw)
        except httpx.HTTPError as e:
            raise ModelUnavailable(f"连不上模型 {self.url}：{type(e).__name__} {e}") from e

    def status(self) -> dict:
        try:
            r = self._http.get(f"{self.url}/status")
        except httpx.HTTPError as e:
            raise ModelUnavailable(f"连不上模型 {self.url}：{type(e).__name__} {e}") from e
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
        """极小的请求：隔一阵发一个，模型就不会因为空闲被卸载（秘书网关要它随时能答）。"""
        body = {"model": self.model, "messages": [{"role": "user", "content": "1"}], "max_tokens": 1,
                "reasoning_effort": "none"}
        r = self._post(f"{self.url}/chat/completions", 300, json=body)
        if r.status_code != 200:
            raise ModelUnavailable(f"保持加载的请求返回 {r.status_code}：{r.text[:300]}")

    def ask(self, content: list[dict], max_tokens: int = 1024, abort: Abort | None = None, *, schema: dict,
            think: str = "none") -> tuple[dict, dict | None, float]:
        """返回（回答的 JSON 对象，模型报的 token 数，用了几秒）。max_tokens 是给回答的，思考的另加。"""
        body = {"model": self.model, "messages": [{"role": "user", "content": content}],
                "temperature": 0.2, "max_tokens": max_tokens + (0 if think == "none" else THINK_TOKENS), "reasoning_effort": think,
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}}
        t0 = time.monotonic()
        r = self._post(f"{self.url}/chat/completions", 300, abort, json=body)
        took = time.monotonic() - t0
        if r.status_code != 200:
            raise ModelUnavailable(f"模型返回 {r.status_code}：{r.text[:300]}")
        data = r.json()
        text = data["choices"][0]["message"]["content"]
        try:
            ans = json.loads(text)
        except ValueError as e:
            raise BadAnswer(f"回答不是 JSON：{text[:500]}") from e
        return ans, data.get("usage"), took


STRING, STRINGS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}


def schema(**props) -> dict:
    """给 ask(schema=…) 用的一个对象：这些字段都要有，照这个次序写，不许多别的。"""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def make_vision(s: Settings) -> Vision | None:
    if not s.vision_url:
        return None
    return Vision(s.vision_url, s.vision_model, key=s.vision_key)
