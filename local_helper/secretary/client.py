"""Python 写的参考客户端：照 docs/秘书接口.md 做 App 那一半。测试用它走真实的 HTTP；写 App 的人拿它当对照。

  c = Client.from_invite(配对那一行, platform="ios")       # 生成签名钥匙（App 里在 Secure Enclave）和推送钥匙
  c.pair("我的 iPhone")                                      # POST /v1/pair，keyid="pair"，算出时差
  c.hello()                                                  # 对时间、换 Mac 的公钥
  page = c.sync("0")                                         # 增量同步
  for ev in c.send(对话, 消息编号, "你好"): …                 # 发消息，一行一个事件（中途 break 就是断线）
  for ev in c.events(对话, 轮次, after=已收到的最大 n): …      # 断线后接着收
  c.cancel(对话, 轮次)

每个请求：信封 JSON 补到 1024 的整数倍 → 用 ohttp_keys 的第一把封成一块 → 签名 → POST；
回答边收边解（wire.ResponseOpener），按 \\n 切行。外层不是 200 抛 OuterError；里面的状态不是 200/201 抛 ApiError。
"""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from typing import Iterator

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from . import wire


class OuterError(Exception):
    """外层错误（第 1.7 节）：没加密，可能是假的；只提示。problem 是 date / ohttp-key 或 None。"""

    def __init__(self, status: int, body: bytes):
        self.status = status
        self.problem = json.loads(body)["type"].rsplit("#", 1)[1] if body else None
        super().__init__(f"外层 {status} {self.problem or ''}")


class ApiError(Exception):
    """里面的错误（第 3.5 节）。"""

    def __init__(self, status: int, body: dict):
        self.status, self.body = status, body
        super().__init__(f"{status} {body.get('error')}：{body.get('detail')}")


def now_ms() -> int:
    return int(time.time() * 1000)


class Answer:
    """一条回答：边收边解，一行一个 JSON。没收到最后一块就断了：lines() 最后抛 wire.Incomplete。"""

    def __init__(self, r: httpx.Response, opener: wire.ResponseOpener):
        self.r, self.opener, self.chunks = r, opener, []

    def lines(self) -> Iterator[dict]:
        buf = b""
        for data in self.r.iter_raw():
            pt = self.opener.feed(data)
            if pt:
                self.chunks.append(pt)
            buf += pt
            while b"\n" in buf:
                one, buf = buf.split(b"\n", 1)
                yield json.loads(one)
        buf += self.opener.close()
        while b"\n" in buf:
            one, buf = buf.split(b"\n", 1)
            yield json.loads(one)
        assert not buf.strip(), "回答最后一行没有 \\n"


class Client:
    def __init__(self, url: str, ohttp_keys: bytes, push_keys: list[dict], *, platform: str = "ios",
                 http: httpx.Client | None = None):
        wire.parse_ohttp_keys(ohttp_keys)                        # 格式不对就整张丢掉
        self.url, self.ohttp_keys, self.push_keys, self.platform = url, ohttp_keys, push_keys, platform
        self.http = http or httpx.Client(timeout=httpx.Timeout(80.0, connect=5.0), trust_env=False)   # 长轮询 50 秒，超时设 75 秒以上；直连，不走系统的代理
        self.sign_key = ec.generate_private_key(ec.SECP256R1())
        self.push_key = ec.generate_private_key(ec.SECP256R1()) if platform == "ios" else None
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
        c = cls(inv["local"] if local else inv["url"], wire.unb64(inv["ohttp_keys"]), inv["push_keys"], **kw)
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

    @contextmanager
    def request(self, method: str, path: str, body: dict, **kw) -> Iterator[Answer]:
        raw, headers, ctx, enc = self.seal(method, path, body, **kw)
        with self.http.stream("POST", self.url, content=raw, headers=headers) as r:
            if r.status_code != 200:
                raise OuterError(r.status_code, r.read())
            yield Answer(r, wire.ResponseOpener(ctx, enc))

    def call(self, method: str, path: str, body: dict | None = None, **kw) -> dict:
        """普通接口：状态行 + 一个对象。"""
        with self.request(method, path, body or {}, **kw) as a:
            lines = list(a.lines())
        status, obj = lines[0]["status"], lines[1]
        if status not in (200, 201):
            raise ApiError(status, obj)
        return obj

    def stream(self, method: str, path: str, body: dict) -> Iterator[dict]:
        """流式接口：一行一个事件，到 done 或 error 为止。中途不再迭代（关掉生成器）就是断线。"""
        with self.request(method, path, body) as a:
            it = a.lines()
            status = next(it)["status"]
            if status != 200:
                raise ApiError(status, next(it))
            yield from it

    # ───────────── 接口（第 2.2、3 节）─────────────

    def pair(self, name: str, *, app_version: str = "1.0 (1)", os_version: str = "iOS 27.1") -> dict:
        sent = now_ms()
        out = self.call("POST", "/v1/pair", {
            "code": self.code, "name": name, "platform": self.platform,
            "sign_pub": wire.b64(wire.p256_public(self.sign_key)),
            "push_pub": wire.b64(wire.p256_public(self.push_key)) if self.push_key else None,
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
        self.ohttp_keys, self.push_keys = keys, out["push_keys"]
        return out

    def sync(self, after: str = "0", *, limit: int = 200, wait: int = 0) -> dict:
        return self.call("GET", "/v1/sync", {"after": after, "limit": limit, "wait": wait})

    def send(self, conversation_id: str, message_id: str, text: str, tz: str | None = None, written_ms: int | None = None,
             *, scope: dict | None = None) -> Iterator[dict]:
        """tz：这台设备的时区（IANA 名字）；不给，入口按 Mac 的时区算提醒的时间。written_ms：按下发送的时刻；不给，算收到的时刻。"""
        return self.stream("POST", "/v1/messages", {"conversation_id": conversation_id, "message_id": message_id,
                                                    "text": text, **({"tz": tz} if tz else {}), **({"scope": scope} if scope is not None else {}),
                                                    **({} if written_ms is None else {"written_ms": written_ms})})

    def events(self, conversation_id: str, turn: int, after: int | None = None) -> Iterator[dict]:
        return self.stream("GET", f"/v1/conversations/{conversation_id}/turns/{turn}/events",
                           {} if after is None else {"after": after})

    def cancel(self, conversation_id: str, turn: int) -> dict:
        return self.call("POST", f"/v1/conversations/{conversation_id}/turns/{turn}/cancel")

    def operation(self, operation_id: str, action="status", *, args=None) -> dict:
        """Observe, cancel, or continue the same approved operation, never grant it."""
        return self.call("POST", f"/v1/tool-operations/{operation_id}/{action}",
                         {} if args is None else {"args": args})

    def turn(self, conversation_id: str, turn: int) -> dict:
        return self.call("GET", f"/v1/conversations/{conversation_id}/turns/{turn}")

    def banner(self, message_id: str) -> dict:
        """秘书的一条消息（主动说的，或一轮的回答「对话/第几轮」），此刻通知上写什么（第 3.14 节）：{"title", "body", "freshness"}。"""
        return self.call("GET", f"/v1/messages/{message_id}/banner")

    def push_token(self, token: str, env: str = "sandbox") -> dict:
        return self.call("PUT", "/v1/push-token", {"token": token, "env": env})

    def reminder(self, reminder_id: str, **patch) -> dict:
        return self.call("PATCH", f"/v1/reminders/{reminder_id}", patch)

    def upload(self, records: list[dict]) -> dict:
        """手机采集的一批（第 3.6 节）：{"records", "new", "refused"}；这批永远收不了抛 ApiError（422 bad_batch），
        引用的文件没传全抛 ApiError（409 missing_blobs）。"""
        return self.call("POST", "/v1/batches", {"records": records})

    def memos(self, ext_ids: list[str]) -> list[dict]:
        """自己传的口述备忘转出的文字（第 3.8 节）：每条 {ext_id, status, …}，顺序和 ext_ids 一样。"""
        return self.call("POST", "/v1/memos", {"ext_ids": ext_ids})["memos"]

    def memory(self) -> list[dict]:
        """在用的每一条记住的事（第 3.10 节），照两个文件里的先后，后面是以前的（was 不是空的）。"""
        return self.call("GET", "/v1/memory")["memory"]

    def remember(self, kind: str, line: str) -> dict:
        """在 App 里加一条：kind 是 fact、habit。"""
        return self.call("POST", "/v1/memory", {"kind": kind, "line": line})["memory"]

    def rewrite(self, memory_id: str, line: str | None, seen: str) -> dict:
        """在 App 里改一条（不在用的回到在用）；line=None：不用了。seen：屏幕上看到的那一句，和现在的不一样是 409 changed，带现在的那一条。"""
        return self.call("PATCH", f"/v1/memory/{memory_id}", {"line": line, "seen": seen})["memory"]

    def undo(self, memory_id: str, seen: str) -> dict:
        """撤销“记下了”：它换掉过的那条回来。seen 同上。"""
        return self.call("PATCH", f"/v1/memory/{memory_id}", {"status": "removed", "seen": seen})["memory"]

    def correction(self, correction_id: str, **patch) -> dict:
        """撤销在对话里的一处改动（第 3.11 节）：status="undone"。"""
        return self.call("PATCH", f"/v1/corrections/{correction_id}", patch)["correction"]

    def learn(self, learn_id: str, **body) -> dict:
        """答“以后都这样吗”（第 3.12 节）：answer="yes" / "no"，或 answer="edit", line="改过的一句"。
        发不发云端的：answer="once" / "always" / "never"，都带 seen="健康、钱"（看到的那张卡片问的是哪几类）。"""
        return self.call("PATCH", f"/v1/learn/{learn_id}", body)["learn"]

    def consent(self) -> list[dict]:
        """发不发云端：五类此刻的授权（第 3.13 节）。"""
        return self.call("GET", "/v1/consent")["topics"]

    def set_consent(self, topic: str, send: bool | None) -> dict:
        """改一类：True 以后都发、False 不发、None 每次先问。返回这一类现在的样子。"""
        return self.call("PUT", f"/v1/consent/{topic}", {"send": send})

    def decisions(self, **query) -> dict:
        """替你定的事（第 3.9 节）：limit、before、mine，筛法最多一种（reminder_id、message_id、conversation_id + turn、memory_id）。"""
        return self.call("GET", "/v1/decisions", query)

    # ───────────── 传文件（第 3.7 节）─────────────

    def held(self, shas: list[str]) -> dict:
        return self.call("POST", "/v1/blobs/held", {"sha256": shas})

    def put_chunk(self, sha: str, offset: int, size: int, data: bytes, mime: str | None = None, source: str = "iphone:voice") -> dict:
        """source：这个文件是哪个来源的。App 只传口述备忘的录音。"""
        body = {"offset": offset, "size": size, "data": wire.b64(data), "source": source}
        if mime is not None:
            body["mime"] = mime
        return self.call("PUT", f"/v1/blobs/sha256:{sha}", body)

    def put_file(self, data: bytes, mime: str | None = None, chunk: int = 512 * 1024) -> str:
        """照 App 的做法传一个文件：先问 held（有了就不传；传到一半就从 partial 接着），再一块一块 PUT；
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

    # ───────────── 通知扩展那一半（第 4.5 节）─────────────

    def open_push(self, apns_payload: bytes) -> dict:
        lh = json.loads(apns_payload)["lh"]
        mac = next(k for k in self.push_keys if k["k"] == lh["k"])
        plain = wire.open_push(wire.p256_raw(self.push_key), wire.unb64(mac["pub"]), wire.unb64(lh["e"]),
                               wire.unb64(lh["c"]))
        assert len(plain) == wire.PUSH_BYTES
        return json.loads(plain)


def follow(events: Iterator[dict], seen: dict | None = None) -> dict:
    """照 App 的做法收一轮：按 n 丢掉收到过的 delta，done 用 done.message.text 换掉拼出来的全文。
    seen 是上次断线时的状态（接着收时传回来）：{"n": 最大的 n, "text": 拼到的, "end": 结尾的事件, "events": […]}。"""
    st = seen if seen is not None else {"n": -1, "text": "", "end": None, "events": []}
    for ev in events:
        st["events"].append(ev)
        if ev["type"] in ("done", "error"):
            st["end"] = ev
            if ev["type"] == "done":
                st["text"] = ev["message"]["text"]
            continue
        if "n" not in ev or ev["n"] <= st["n"]:
            continue
        st["n"] = ev["n"]
        if ev["type"] == "delta":
            st["text"] += ev["text"]
    return st
