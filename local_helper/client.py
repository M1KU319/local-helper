"""本机受权读写客户端。手机录音使用独立的配对入口。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

import httpx
import zstandard

_SURROGATE = re.compile("[\ud800-\udfff]")


class UploadError(Exception):
    def __init__(self, status: int, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body

    @property
    def retryable(self) -> bool:
        """网络问题、服务器忙：等会儿再试。其余：这批有问题，隔离。"""
        return self.status >= 500 or self.status in (408, 429)

def temporary(e: Exception) -> bool:
    """可以延后重试的错误：连不上、断在半路、超时，那头 5xx、太忙。
    令牌不对、地址写错不是：等多久都一样，要人来改。"""
    if isinstance(e, UploadError):
        return e.retryable
    if isinstance(e, httpx.HTTPStatusError):
        return UploadError(e.response.status_code, None).retryable
    return isinstance(e, httpx.TransportError) and not isinstance(e, (httpx.UnsupportedProtocol, httpx.LocalProtocolError))


def storable(v: Any) -> Any:
    """总账存得下的样子：PostgreSQL 的 jsonb 不收 NUL（去掉），UTF-8 写不出落单的代理项（换成 �）。
    仅用于比对并拒绝无法原样保存的输入。"""
    if isinstance(v, str):
        return _SURROGATE.sub("\ufffd", v.replace("\x00", ""))
    if isinstance(v, dict):
        return {storable(k): storable(x) for k, x in v.items()}
    return [storable(x) for x in v] if isinstance(v, list) else v


def receipt_counts(receipt: Any, sent: int) -> dict[str, int] | None:
    """桌面回执（docs/protocol.md）说清了送去的 sent 条各是什么着落：返回 new、same、refused，都是整数。
    缺一项、不是整数、加起来对不上：None，不知道收下没有。回执里别的内容不带出来，那头可能把正文抄回来。"""
    if not isinstance(receipt, dict) or receipt.get("status") not in ("stored", "duplicate"):
        return None
    counts = {k: receipt.get(k) for k in ("new", "same", "refused")}
    if any(type(n) is not int or n < 0 for n in (receipt.get("records"), *counts.values())):        # True 也不算 1
        return None
    return counts if receipt["records"] == sent == sum(counts.values()) else None


class Client:
    def __init__(self, base_url: str = "", token: str = "", http: httpx.Client | None = None):
        self.http = http or httpx.Client(base_url=base_url, timeout=120, trust_env=False)
        self.headers = {"Authorization": f"Bearer {token}"}

    def _check(self, r: httpx.Response) -> dict:
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = r.text
            raise UploadError(r.status_code, body)
        return r.json()

    def exchange(self, sources: list[str]) -> dict:
        """只确认投递授权，不返回档案内容。"""
        return self._check(self.http.post("/v1/exchange", json={"sources": sources}, headers=self.headers))

    def status(self) -> dict:
        return self._check(self.http.get("/v1/status", headers=self.headers))

    def upload(self, records: list[dict], *, compress: bool = True) -> dict:
        header = {"local_helper_batch": 1, "created_ms": int(time.time() * 1000)}
        lines = [json.dumps(header, ensure_ascii=False, separators=(",", ":"))]
        lines += [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records]
        return self.put_batch(("\n".join(lines) + "\n").encode("utf-8"), compress)

    def put_batch(self, jsonl: bytes, compress: bool = True) -> dict:
        raw = zstandard.ZstdCompressor(level=6).compress(jsonl) if compress else jsonl
        sha = hashlib.sha256(raw).hexdigest()
        return self._check(self.http.put(f"/v1/batches/sha256:{sha}", content=raw, headers=self.headers))

    def get(self, path: str, **params) -> dict:
        return self._check(self.http.get(path, params={k: v for k, v in params.items() if v is not None},
                                         headers=self.headers))
