"""仅供合成测试的 App 客户端（加密层、配对见 docs/protocol.md，历史章节编号见该页的旧协议链接）。测试用它走真的加密层；写 App 的人拿它当对照。

  c = Client.from_invite(配对那一行, platform="ios", http=测试传输)       # 生成签名钥匙（App 里在 Secure Enclave）
  c.pair("我的 iPhone")                                      # POST /v1/pair，keyid="pair"，算出时差
  c.hello()                                                  # 对时间、换 Mac 的公钥
  sha = c.put_file(录音)                                     # 分块传，断了从 Mac 收到的地方接着
  c.upload([记录, …])                                        # 送一批
  c.memos([编号, …], kind="owner.note")                      # 这些手记里哪些在 Mac 上彻底删了

每个请求：信封 JSON 补到 1024 的整数倍 → 用 ohttp_keys 的第一把封成一块 → 签名 → POST；
回答解开（wire.ResponseOpener）是两行：状态行和一个对象。外层不是 200 抛 OuterError；里面的状态不是 200/201 抛 ApiError；
没收到最后一块抛 wire.Incomplete。
"""

from __future__ import annotations

import hashlib
import json
import time

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from local_helper.secretary import wire

VOICE, AAC, CHUNK = "iphone:voice", "audio/aac", 512 * 1024      # 文件只传口述备忘的录音，一块最多 512 KiB


class OuterError(Exception):
    """外层错误（第 1.7 节）：没加密，可能是假的；只提示。problem 是 date / ohttp-key 或 None。"""

    def __init__(self, status: int, body: bytes):
        self.status = status
        self.problem = json.loads(body)["type"].rsplit("#", 1)[1] if body else None
        super().__init__(f"外层 {status} {self.problem or ''}")


class ApiError(Exception):
    """里面的错误。"""

    def __init__(self, status: int, body: dict):
        self.status, self.body = status, body
        super().__init__(f"{status} {body.get('error')}：{body.get('detail')}")


def now_ms() -> int:
    return int(time.time() * 1000)


class Client:
    def __init__(self, url: str, ohttp_keys: bytes, *, http: httpx.Client, platform: str = "ios"):
        wire.parse_ohttp_keys(ohttp_keys)                        # 格式不对就整张丢掉
        self.url, self.ohttp_keys, self.platform = url, ohttp_keys, platform
        self.http = http
        self.sign_key = ec.generate_private_key(ec.SECP256R1())
        self.device_id: str | None = None
        self.code: str | None = None
        self.offset_ms = 0

    @classmethod
    def from_invite(cls, line: str, *, local: bool = True, **kw) -> "Client":
        """读配对的那一行（二维码里的，或 pair.sock 给的）。local：连本机地址（Mac 版），否则连外部地址（iPhone）。"""
        inv = json.loads(line)
        if inv["lh_pair"] != 1:
            raise ValueError("配对格式不是第 1 版")
        if inv["exp_ms"] <= now_ms():
            raise ValueError("配对码过期了")
        c = cls(inv["local"] if local else inv["url"], wire.unb64(inv["ohttp_keys"]), **kw)
        c.code = inv["code"]
        return c

    # ───────────── 一个请求 ─────────────

    def created(self) -> int:
        return (now_ms() + self.offset_ms) // 1000

    def seal(self, method: str, path: str, body: dict, *, keyid: str | None = None, created: int | None = None):
        """（外层正文，头，HPKE 上下文，enc）。"""
        cfg = wire.parse_ohttp_keys(self.ohttp_keys)[0]
        raw, ctx, enc = wire.seal_request(cfg["pub"], cfg["key_id"],
                                          [wire.pad_envelope({"method": method, "path": path, "body": body})])
        headers = wire.signed_headers(raw, self.sign_key, keyid or self.device_id,
                                      created if created is not None else self.created())
        return raw, headers, ctx, enc

    def exchange(self, method: str, path: str, body: dict, **kw) -> tuple[int, dict]:
        """发一个信封，拿回里面的状态和对象，不管成没成。"""
        raw, headers, ctx, enc = self.seal(method, path, body, **kw)
        r = self.http.post(self.url, content=raw, headers=headers)
        if r.status_code != 200:
            raise OuterError(r.status_code, r.content)
        opener = wire.ResponseOpener(ctx, enc)
        text = opener.feed(r.content) + opener.close()
        status, obj, rest = text.split(b"\n")
        assert not rest, "回答最后一行没有 \\n"
        return json.loads(status)["status"], json.loads(obj)

    def call(self, method: str, path: str, body: dict | None = None, **kw) -> dict:
        status, obj = self.exchange(method, path, body or {}, **kw)
        if status not in (200, 201):
            raise ApiError(status, obj)
        return obj

    # ───────────── 接口 ─────────────

    def pair(self, name: str, *, app_version: str = "1.0 (1)", os_version: str = "iOS 27.1") -> dict:
        sent = now_ms()
        out = self.call("POST", "/v1/pair", {
            "code": self.code, "name": name, "platform": self.platform,
            "sign_pub": wire.b64(wire.p256_public(self.sign_key)),
            "app_version": app_version, "os_version": os_version}, keyid="pair")
        self.device_id = out["device_id"]
        self.offset_ms = out["server_time_ms"] - (sent + now_ms()) // 2
        return out

    def hello(self, *, app_version: str = "1.0 (1)", os_version: str = "iOS 27.1") -> dict:
        sent = now_ms()
        out = self.call("POST", "/v1/hello", {"app_version": app_version, "os_version": os_version})
        self.offset_ms = out["server_time_ms"] - (sent + now_ms()) // 2
        keys = wire.unb64(out["ohttp_keys"])
        wire.parse_ohttp_keys(keys)
        self.ohttp_keys = keys
        return out

    def upload(self, records: list[dict]) -> dict:
        """采集的一批：{"records", "new", "same", "refused"}；这批永远收不了抛 ApiError（422 bad_batch），
        引用的录音没传全抛 ApiError（409 missing_blobs）。"""
        return self.call("POST", "/v1/batches", {"records": records})

    def memos(self, ext_ids: list[str], kind: str | None = None) -> list[dict]:
        """这些里在 Mac 上彻底删了的：[{"ext_id", "status": "erased"}]。kind：owner.note、owner.correction、voice.memo；不写是录音，以前的 iPhone 版就这样问。
        别的都不在里面，不说还在不在、收没收到过：不在里面、没答上来，都不能当成还在。重新配对以前送的也问得到。
        没有明写着允许这台设备看这个来源的，抛 ApiError（403 not_authorized）。"""
        return self.call("POST", "/v1/memos", {"ext_ids": ext_ids} if kind is None else {"kind": kind, "ext_ids": ext_ids})["memos"]

    # ───────────── 传录音 ─────────────

    def held(self, shas: list[str]) -> dict:
        return self.call("POST", "/v1/blobs/held", {"sha256": shas})

    def put_chunk(self, sha: str, offset: int, size: int, data: bytes, mime: str | None = AAC, source: str = VOICE) -> dict:
        body = {"offset": offset, "size": size, "data": wire.b64(data), "source": source}
        if mime is not None:
            body["mime"] = mime
        return self.call("PUT", f"/v1/blobs/sha256:{sha}", body)

    def put_file(self, data: bytes, mime: str | None = AAC, chunk: int = CHUNK) -> str:
        """照 App 的做法传一个录音：先问 held（有了就不传；传到一半就从 partial 接着），再一块一块 PUT；
        回 409 offset_mismatch 就从它说的 received 接着。返回指纹。"""
        sha = hashlib.sha256(data).hexdigest()
        h = self.held([sha])
        if sha in h["held"]:
            return sha
        offset = h["partial"].get(sha, 0)
        while offset < len(data):
            try:
                out = self.put_chunk(sha, offset, len(data), data[offset:offset + chunk], mime)
            except ApiError as e:
                if e.body["error"] != "offset_mismatch":
                    raise
                offset = e.body["received"]
                continue
            if out["status"] in ("stored", "exists"):
                break
            offset = out["received"]
        return sha
