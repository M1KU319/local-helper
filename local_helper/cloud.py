"""云端大模型：OpenAI 格式的聊天接口（默认 Gemini），边生成边传回。只有秘书网关（gateway.py）调它，发出去的都已换成代号。

换一家只改 .env 里的三项：LOCAL_HELPER_CLOUD_URL（OpenAI 格式的根，…/chat/completions 的上一级）、
LOCAL_HELPER_CLOUD_MODEL、LOCAL_HELPER_CLOUD_KEY。出错原样报出来，不重试、不换别家。
点停止（abort.py）：马上断开连接；每个请求都新建连接（Connection: close），断得到。
地址必须是 https：系统开着代理时照它走，代理只看到连的是哪台。只有 http://127.0.0.1（联调、测试的假云端）例外，直连。
"""

from __future__ import annotations

import json
from typing import Iterator

import httpx

from .abort import Abort
from .config import Settings


class CloudError(Exception):
    """云端返回了错误。"""


class Cloud:
    def __init__(self, url: str, model: str, key: str, *, transport: httpx.BaseTransport | None = None):
        self.url, self.model = url.rstrip("/"), model
        u = httpx.URL(url)
        if u.scheme != "https" and (u.scheme, u.host) != ("http", "127.0.0.1"):
            raise ValueError(f"云端的地址要是 https：{url}（.env 的 LOCAL_HELPER_CLOUD_URL）")
        self._http = httpx.Client(headers={"Authorization": f"Bearer {key}", "Connection": "close"}, transport=transport,
                                  timeout=httpx.Timeout(120.0, connect=10.0), trust_env=u.scheme == "https")

    def stream(self, messages: list[dict], usage: dict, state: dict, abort: Abort | None = None) -> Iterator[str]:
        """一块一块吐出回答的文字；云端报的 token 数写进 usage。
        state["called"]：请求发没发出去。开始发就是 True；连不上（连接没建起来）改回 False；
        点了停止：请求头写出去了才算 True。停止后流读到的是连接断开，调用方自己查 abort。"""
        body = {"model": self.model, "messages": messages, "stream": True, "stream_options": {"include_usage": True}}
        state["called"], sent = True, {}
        try:
            with self._http.stream("POST", f"{self.url}/chat/completions", json=body,
                                   extensions={"trace": abort.trace(sent)} if abort else None) as r:
                if r.status_code != 200:
                    raise CloudError(f"云端返回 {r.status_code}：{r.read().decode(errors='replace')[:500]}")
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    chunk = json.loads(data)
                    if "error" in chunk:
                        raise CloudError(f"云端报错：{json.dumps(chunk['error'], ensure_ascii=False)[:500]}")
                    usage.update(chunk.get("usage") or {})
                    for c in chunk.get("choices") or []:
                        if text := (c.get("delta") or {}).get("content"):
                            yield text
        except httpx.HTTPError as e:
            state["called"] = (sent.get("sent", False) if abort and abort.fired
                               else not isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)))
            raise CloudError(f"连不上云端 {self.url}：{type(e).__name__} {e}") from e


def make_cloud(s: Settings) -> Cloud | None:
    """没配 key：None，秘书每一轮只在本机答。"""
    return Cloud(s.cloud_url, s.cloud_model, s.cloud_key) if s.cloud_key else None
