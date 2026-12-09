"""本地模型：局域网 Windows 上的 Qwen（OpenAI 格式，能看图），前面有个代理管加载、换档、卸载。

接口见 docs/模型接口.md。这里只包一层 HTTP；什么时候调由 projections/worker.py 定。
  · status()：GET /proxy/status。不加载模型，也不把空闲计时清零（/metrics、/slots 会清零，不调）。
  · wake(tier)：POST /proxy/wake?tier=…，加载这一档；加载着别的档时换过去。
  · ask(content)：POST /v1/chat/completions，关思考、temperature 0.2、只出一个 JSON 对象。给 abort（abort.py）：点停止时马上断开。
    给 schema（JSON Schema）：代理按它约束输出（llama.cpp 的语法），字段、类型、可选值都只能照它写。
  · ping()：极小的聊天请求（1 个 token），让代理别因为空闲把模型卸载；模型休眠时它会先加载。
  · describe(content)：ask，再查看图描述要的字段。
"""

from __future__ import annotations

import json
import time

import httpx

from .abort import Abort
from .config import Settings


class ModelUnavailable(Exception):
    """连不上、代理出错：后台活过一会儿再试。"""


class BadAnswer(Exception):
    """这一次的回答不能用（代理说结构化输出失败、不是 JSON、缺字段）：记下来，跳过。"""


class Vision:
    def __init__(self, url: str, model: str, *, key: str | None = None,
                 transport: httpx.BaseTransport | None = None):
        if not model:
            raise ValueError("配了 LOCAL_HELPER_VISION_URL 就要配 LOCAL_HELPER_VISION_MODEL")
        self.url = url.rstrip("/")                 # OpenAI 格式的根，…/v1
        self.root = self.url.removesuffix("/v1")   # 代理的根，/proxy/… 在这里
        self.model = model
        headers = {"Connection": "close", **({"Authorization": f"Bearer {key}"} if key else {})}   # 每个请求新连接：abort.py
        self._http = httpx.Client(headers=headers, transport=transport, timeout=httpx.Timeout(10.0, connect=5.0))

    def _post(self, url: str, timeout: float, abort: Abort | None = None, **kw) -> httpx.Response:
        try:
            return self._http.post(url, timeout=httpx.Timeout(timeout, connect=5.0),
                                   extensions={"trace": abort.trace()} if abort else None, **kw)
        except httpx.HTTPError as e:
            raise ModelUnavailable(f"连不上模型 {self.root}：{type(e).__name__} {e}") from e

    def status(self) -> dict:
        try:
            r = self._http.get(f"{self.root}/proxy/status")
        except httpx.HTTPError as e:
            raise ModelUnavailable(f"连不上模型 {self.root}：{type(e).__name__} {e}") from e
        if r.status_code != 200:
            raise ModelUnavailable(f"代理 /proxy/status 返回 {r.status_code}：{r.text[:300]}")
        return r.json()

    def tier(self, status: dict) -> str:
        """我们用的模型在代理里叫哪一档。"""
        for t in status["available_tiers"]:
            if t["model_id"] == self.model:
                return t["tier"]
        raise ValueError(f"代理里没有 {self.model} 这一档：{[t['model_id'] for t in status['available_tiers']]}")

    def wake(self, tier: str) -> None:
        """加载这一档（加载着别的档时换过去），加载完才返回（约 65–70 秒）。"""
        r = self._post(f"{self.root}/proxy/wake", 300, params={"tier": tier})
        if r.status_code != 200:
            raise ModelUnavailable(f"代理 /proxy/wake 返回 {r.status_code}：{r.text[:300]}")

    def ping(self) -> None:
        """极小的请求：代理一小时没请求就卸载模型，隔一阵发一个让它一直加载着（秘书网关要它随时能答）。"""
        body = {"model": self.model, "messages": [{"role": "user", "content": "1"}], "max_tokens": 1,
                "chat_template_kwargs": {"enable_thinking": False}}
        r = self._post(f"{self.url}/chat/completions", 300, json=body)
        if r.status_code != 200:
            raise ModelUnavailable(f"保持加载的请求返回 {r.status_code}：{r.text[:300]}")

    def ask(self, content: list[dict], max_tokens: int = 1024, abort: Abort | None = None, schema: dict | None = None
            ) -> tuple[dict, dict | None, float]:
        """返回（回答的 JSON 对象，模型报的 token 数，用了几秒）。"""
        fmt = ({"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}} if schema
               else {"type": "json_object"})
        body = {"model": self.model, "messages": [{"role": "user", "content": content}],
                "temperature": 0.2, "max_tokens": max_tokens, "response_format": fmt,
                "chat_template_kwargs": {"enable_thinking": False}}
        t0 = time.monotonic()
        r = self._post(f"{self.url}/chat/completions", 300, abort, json=body)
        took = time.monotonic() - t0
        if r.status_code == 502 and "structured_output_failed" in r.text:
            raise BadAnswer(f"代理说结构化输出失败：{r.text[:500]}")
        if r.status_code != 200:
            raise ModelUnavailable(f"模型返回 {r.status_code}：{r.text[:300]}")
        data = r.json()
        text = data["choices"][0]["message"]["content"]
        try:
            ans = json.loads(text)
        except ValueError as e:
            raise BadAnswer(f"回答不是 JSON：{text[:500]}") from e
        if not isinstance(ans, dict):
            raise BadAnswer(f"回答不是 JSON 对象：{text[:500]}")
        return ans, data.get("usage"), took

    def describe(self, content: list[dict]) -> tuple[dict, dict | None, float]:
        """返回（{what, details, entities, category}，模型报的 token 数，用了几秒）。"""
        ans, usage, took = self.ask(content)
        if not (isinstance(ans.get("what"), str) and isinstance(ans.get("details"), list)
                and isinstance(ans.get("entities"), list) and isinstance(ans.get("category"), str)):
            raise BadAnswer(f"回答缺字段：{json.dumps(ans, ensure_ascii=False)[:500]}")
        out = {"what": ans["what"], "details": [str(x) for x in ans["details"]],
               "entities": [str(x) for x in ans["entities"]], "category": ans["category"]}
        return out, usage, took


def schema(**props) -> dict:
    """给 ask(schema=…) 用的一个对象：这些字段都要有，不许多别的。"""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def make_vision(s: Settings) -> Vision | None:
    if not s.vision_url:
        return None
    return Vision(s.vision_url, s.vision_model, key=s.vision_key)
