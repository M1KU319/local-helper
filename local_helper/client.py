"""采集端用的客户端。服务器上的采集器直接用它；iPhone App 照着它的步骤用 Swift 写一遍。

上传一批数据的固定步骤：
  1. 问服务器哪些文件它还没有（/v1/blobs/held）
  2. 把没有的文件按指纹传上去（PUT /v1/blobs/sha256:…）
  3. 把记录写成 JSONL、压缩、算指纹，按指纹上传（PUT /v1/batches/sha256:…）
每一步都可以原样重发，结果不变。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time

import httpx
import zstandard

log = logging.getLogger("local_helper.client")


class UploadError(Exception):
    def __init__(self, status: int, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body

    @property
    def retryable(self) -> bool:
        """网络问题、服务器忙：等会儿再试。其余：这批有问题，隔离。"""
        return self.status >= 500 or self.status in (408, 429)


class Client:
    def __init__(self, base_url: str = "", token: str = "", http: httpx.Client | None = None):
        self.http = http or httpx.Client(base_url=base_url, timeout=120)
        self.headers = {"Authorization": f"Bearer {token}"}

    def _check(self, r: httpx.Response) -> dict:
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = r.text
            raise UploadError(r.status_code, body)
        return r.json()

    @classmethod
    def pair(cls, base_url: str, code: str, name: str, platform: str,
             http: httpx.Client | None = None) -> tuple["Client", dict]:
        http = http or httpx.Client(base_url=base_url, timeout=120)
        r = http.post("/v1/pair", json={"code": code, "name": name, "platform": platform})
        if r.status_code >= 400:
            raise UploadError(r.status_code, r.text)
        out = r.json()
        return cls(token=out["token"], http=http), out

    def exchange(self, sources: list[str]) -> dict:
        return self._check(self.http.post("/v1/exchange", json={"sources": sources}, headers=self.headers))

    def status(self) -> dict:
        return self._check(self.http.get("/v1/status", headers=self.headers))

    def put_blob(self, data: bytes, mime: str | None = None) -> str:
        sha = hashlib.sha256(data).hexdigest()
        headers = dict(self.headers)
        if mime:
            headers["Content-Type"] = mime
        self._check(self.http.put(f"/v1/blobs/sha256:{sha}", content=data, headers=headers))
        return sha

    def upload(self, records: list[dict], blobs: dict[str, tuple[bytes, str | None]] | None = None,
               cursors: dict | None = None, compress: bool = True) -> dict:
        """records：每条是一个字典（字段见 docs/protocol.md）。
        blobs：{指纹: (内容, 类型)}，是这批记录引用到的文件。"""
        blobs = blobs or {}
        if blobs:
            held = self._check(self.http.post("/v1/blobs/held", json={"sha256": sorted(blobs)},
                                              headers=self.headers))
            for sha in held["missing"]:
                data, mime = blobs[sha]
                self.put_blob(data, mime)

        header = {"local_helper_batch": 1, "created_ms": int(time.time() * 1000)}
        if cursors:
            header["cursors"] = cursors
        lines = [json.dumps(header, ensure_ascii=False, separators=(",", ":"))]
        lines += [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records]
        return self.put_batch(("\n".join(lines) + "\n").encode("utf-8"), compress)

    def put_batch(self, jsonl: bytes, compress: bool = True) -> dict:
        """返回服务器的回答（docs/protocol.md 第 2 节）。写坏了的几条（bad）没进总账，再送也没用：记一行日志，别的都收下了。"""
        raw = zstandard.ZstdCompressor(level=6).compress(jsonl) if compress else jsonl
        sha = hashlib.sha256(raw).hexdigest()
        out = self._check(self.http.put(f"/v1/batches/sha256:{sha}", content=raw, headers=self.headers))
        for b in out["bad"]:
            log.error("这一批的第 %d 行写坏了，没进总账：%s", b["line"], b["error"])
        return out

    def get(self, path: str, **params) -> dict:
        return self._check(self.http.get(path, params={k: v for k, v in params.items() if v is not None},
                                         headers=self.headers))
