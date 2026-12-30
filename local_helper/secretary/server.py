"""采集入口：配好对的 iPhone、Mac App 把原始记录送进来，只收不答（加密层、配对见 docs/protocol.md，历史章节编号见该页的旧协议链接）。

只有 POST /lh 一个路由，只听 127.0.0.1:8091，正文端到端加密、每个请求设备签名。
另听一个 Unix 套接字 pair.sock，只做一件事：给同一台 Mac 上的 App 一份配对的内容（pairing.py）。
起：uvicorn --factory local_helper.secretary.server:create_app --host 127.0.0.1 --port 8091 --no-access-log --lifespan on

一个请求，按第 1.6 节的顺序（第 1–5 步不读正文，第 1–8 步不解密）：外层检查 → 解密 → 信封里的方法和路径 → ROUTES 里的六个接口之一
→ 回答加密传回。第 9 步解密之前的错是外层错误（没加密）；之后的错放在加密回答里。

收哪些来源看这台设备配对时的平台（ACCEPTS，平台从库里读，不听请求里说的）；每一条写得对不对、和总账合不合归 capture.py，准不准采集、保留归 authorization.py。
录音分块传、断了接着传（uploads.py）；没下文的每小时清一次，吊销设备时马上清。
这里不问模型，不推送，不往外连，也不给看总账里的内容：回答里只有收了几条、自己的文件传到哪儿、问到的几条是不是在 Mac 上彻底删了。
收到的 JSON 哪一层都不许同一个键写两次（wire.loads）；不收的原因是写死的几句，不抄送来的字段名和内容。

吊销的设备拿不到回答：每个回答发出去以前再查一次设备（request）。换钥匙、吊销还经数据库通知（local_helper_secretary）从命令行
传过来：重新读钥匙，马上清吊销的设备没用上的文件。
启动时：先拿一把数据库的咨询锁（同一个库只能有一个入口，拿不到就退出）；没有钥匙就生成，每天查一次换钥匙。
启动里哪一步出错都退出（数据库还没起来也是）；一直跑的后台循环出错：记一行，整个进程退出，等着被重新拉起来。
日志只记异常的类型和出在哪一行，不记内容。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Callable

import psycopg
from cryptography.exceptions import InvalidSignature
from pyhpke import KEMKey

from .. import __version__, authorization, capture, ingest
from ..blobstore import BlobStore
from ..config import Settings
from ..db import make_pool
from ..errors import where
from . import pairing, uploads, wire
from .keys import Keys

log = logging.getLogger("local_helper.secretary")

WINDOW = 60            # created 和入口的时间最多差几秒
SEEN = 2 * WINDOW      # 防重放表留多久：设备的钟快到头（+WINDOW）的请求，过这么久才出时间窗；再晚来的由时间差挡（outer 第 8 步）
WRONG_CODES = 5        # 配对码错几次就作废所有没用的码
QUICK = 4              # 不能排队的几样活另有几个线程、几条数据库连接（Entrance.quickly）
ONE_ENTRANCE = 727275  # 咨询锁：同一个库只能有一个入口（LEDGER_LOCK 是 727274）
PROBLEM = "https://iana.org/assignments/http-problem-types#"
HEADERS = [(b"content-type", wire.RES_TYPE.encode()), (b"incremental", b"?1"),
           (b"cache-control", b"no-store, no-transform")]
ROUTES = [(m, re.compile(p), name) for m, p, name in (
    ("POST", r"/v1/pair", "pair"),
    ("POST", r"/v1/hello", "hello"),
    ("POST", r"/v1/batches", "batches"),
    ("POST", r"/v1/blobs/held", "held"),
    ("PUT", r"/v1/blobs/sha256:([0-9a-f]{64})", "blob"),
    ("POST", r"/v1/memos", "memos"),
)]
# 配对时的平台 → 这台设备能送的来源，不在里面的一律不收。来源配哪几个种类见 capture.PAIRS
ACCEPTS: dict[str, tuple[str, ...]] = {"ios": ("iphone:location", "iphone:manual", uploads.SOURCE), "macos": ("mac:manual",)}
ERASABLE = (capture.NOTE, capture.CORRECTION, capture.VOICE)      # 设备留着自己那一份、要问在 Mac 上删没删的种类（do_memos）


class Outer(Exception):
    """外层错误（第 1.7 节）：没加密的状态码，可能是假的。problem：date 或 ohttp-key。"""

    def __init__(self, status: int, why: str, problem: str | None = None):
        super().__init__(why)
        self.status, self.problem = status, problem


class Api(Exception):
    """里面的错误，放在加密回答里：状态行 + {"error", "detail", …}。"""

    def __init__(self, status: int, error: str, detail: str, **extra):
        super().__init__(detail)
        self.status, self.body = status, {"error": error, "detail": detail, **extra}


@dataclass
class Caller:
    keyid: str                  # 设备编号；配对请求是 pair
    platform: str | None        # ios / macos，配对时定的；配对请求是 None
    base: str                   # 签名底稿：配对请求在第 9 步用请求里的 sign_pub 验
    sig: bytes


async def answer(send, hctx, enc: bytes, status: int, obj: dict) -> None:
    """加密的回答：状态行 + 一个对象。nonce ‖ 块 … ‖ 空的最后一块，一次写完；一块明文最多 16384 字节。"""
    sealer = wire.ResponseSealer(hctx, enc)
    data, out = wire.line({"status": status}) + wire.line(obj), bytearray(sealer.nonce_bytes)
    for i in range(0, len(data), wire.CHUNK_MAX):
        out += sealer.chunk(data[i:i + wire.CHUNK_MAX])
    out += sealer.final()
    await send({"type": "http.response.start", "status": 200, "headers": HEADERS})
    await send({"type": "http.response.body", "body": bytes(out)})


async def plain(send, status: int, problem: str | None = None) -> None:
    """外层回答（没加密）。"""
    body = wire.dumps({"type": PROBLEM + problem}) if problem else b""
    headers = [(b"content-length", str(len(body)).encode())]
    if problem:
        headers.append((b"content-type", b"application/problem+json"))
    if status in (408, 413):                    # 正文没收完
        headers.append((b"connection", b"close"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def read_body(receive) -> bytes | None:
    """读正文；超过 1 MiB 返回 None（不再读，回 413 并断开连接）。"""
    buf, more = bytearray(), True
    while more:
        msg = await receive()
        if msg["type"] == "http.disconnect":
            raise Outer(400, "正文没收完就断了")
        buf += msg.get("body", b"")
        more = msg.get("more_body", False)
        if len(buf) > wire.MAX_BODY:
            return None
    return bytes(buf)


def _int(v, lo: int, hi: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _str(v) -> bool:
    """数据库存得下的字符串：不带空字符、落单的代理项（半个表情）。"""
    return isinstance(v, str) and "\0" not in v and not any("\ud800" <= c <= "\udfff" for c in v)


def _pub(v) -> bytes | None:
    """base64 的 65 字节 P-256 公钥；不对返回 None。"""
    if not isinstance(v, str):
        return None
    try:
        raw = wire.unb64(v)
        wire.p256_load_public(raw)
    except ValueError:
        return None
    return raw


def _envelope(plaintext: bytes) -> dict:
    try:
        env = wire.loads(plaintext)
    except ValueError:
        raise Api(400, "bad_request", "信封不是合法的 JSON，或者同一个键写了两次") from None
    if not (isinstance(env, dict) and env.keys() == {"method", "path", "body"}
            and isinstance(env.get("method"), str) and isinstance(env.get("path"), str)
            and isinstance(env.get("body"), dict)):
        raise Api(400, "bad_request", "信封要有 method、path（字符串）和 body（对象）")
    return env


def _route(caller: Caller, env: dict) -> tuple[str, tuple[str, ...]]:
    """信封要的是哪个接口：（名字，路径里的几段）。"""
    method, path = env["method"], env["path"]
    if (caller.keyid == "pair") != (path == "/v1/pair"):
        raise Api(403, "forbidden", "配对请求只能调 /v1/pair；配好的设备不能再调 /v1/pair")
    for m, rx, name in ROUTES:
        if m == method and (match := rx.fullmatch(path)):
            return name, match.groups()
    raise Api(404, "not_found", "没有这个接口")


def refusal(r, sources: tuple[str, ...]) -> str | None:
    """这台设备送来的一条，只看它自己收不收；不收：为什么。sources：ACCEPTS 里它的平台那一项。capture 说的原因是写死的，不带内容，可以转给设备。"""
    if not isinstance(r, dict) or r.get("source") not in sources:
        return "这台设备不能送这个来源"
    try:
        capture.validate(r)
    except ValueError as e:
        return str(e)
    return None


def _bad_batch(bad: list[dict]) -> Api:
    """有不对的，这批什么都没存。bad：[{"line": 第几条（从 1 数）, "error": 为什么}]，最多列头 ingest.MAX_BAD 条。"""
    first = f"第 {bad[0]['line']} 条：{bad[0]['error']}" if bad else "整批读不了，或者太大"
    return Api(422, "bad_batch", first + (f"（一共 {len(bad)} 条不对）" if len(bad) > 1 else ""), bad=bad[:ingest.MAX_BAD])


def _voice_only(caller: Caller) -> None:
    """文件只有能送录音的设备用得到。"""
    if uploads.SOURCE not in ACCEPTS.get(caller.platform or "", ()):
        raise Api(403, "forbidden", "只有 iPhone 传录音")


def _loop_error(_loop, context: dict) -> None:
    """事件循环里没人接的出错。asyncio 自己的写法带着回调的参数和异常的内容，不用它的。"""
    e = context.get("exception")
    log.error("事件循环里出错：%s", where(e) if e else context["message"])


def _exit() -> None:
    """后台循环坏了：整个进程退出，等着被重新拉起来。"""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1)


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class Entrance:
    """ASGI 应用。blobs 不给就照设置建；clock 是入口的钟（秒）；die：后台循环坏了时怎么退出（测试换掉后两样）。
    用到的设置：dsn、blob_dir、max_batch_bytes、secretary_dir、secretary_url、secretary_local_url、pair_socket。"""

    def __init__(self, settings: Settings, *, blobs: BlobStore | None = None, clock: Callable[[], float] = time.time,
                 die: Callable[[], None] = _exit):
        self.s, self.blobs, self.clock, self.die = settings, blobs, clock, die
        self.keys = Keys(settings.secretary_dir)
        self.batch_lock = threading.Lock()                  # 一批一批地收（_batch）
        self.code_lock = threading.Lock()
        self.wrong_codes = 0                                # 配对码错了几次（入口重启清零）
        self.quick = ThreadPoolExecutor(QUICK, thread_name_prefix="secretary-quick")
        self.stopping = threading.Event()
        self.tasks: set[asyncio.Task] = set()

    # ───────────── ASGI ─────────────

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    try:
                        await self.startup()
                    except Exception as e:  # noqa: BLE001 —— 告诉 uvicorn 起不来：它退出，不开端口
                        log.error("入口起不来：%s", where(e))
                        await send({"type": "lifespan.startup.failed", "message": ""})
                        return
                    await send({"type": "lifespan.startup.complete"})
                else:
                    await self.shutdown()
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        elif scope["type"] == "http":
            await self.request(scope, receive, send)

    async def startup(self) -> None:
        s = self.s
        self.loop = asyncio.get_running_loop()
        self.loop.set_exception_handler(_loop_error)
        # 手工恢复中、演练库或配对套接字不可用时，启动失败也要释放数据库连接和独占锁。
        with ExitStack() as startup:
            self.lock = await asyncio.to_thread(psycopg.connect, s.dsn, autocommit=True)   # 一直拿着，进程退出才放
            startup.callback(self.lock.close)
            if not self.lock.execute("SELECT pg_try_advisory_lock(%s) AS ok", (ONE_ENTRANCE,)).fetchone()[0]:
                log.error("这个库已经有一个入口在跑（咨询锁拿不到）：先停掉它，或者换一个库")
                raise RuntimeError("已经有一个入口")
            self.pool = make_pool(s.dsn)
            startup.callback(self.pool.close)
            self.quick_pool = make_pool(s.dsn, QUICK)
            startup.callback(self.quick_pool.close)
            if self.blobs is None:
                self.blobs = BlobStore(s.blob_dir)
            await asyncio.to_thread(self.keys.rotate)
            self.pair_socket = await pairing.listen(self.pool, s, self.keys)
            startup.pop_all()  # 正常启动后由 shutdown 收尾
        self.listen_thread = threading.Thread(target=self.listen, name="secretary-listen", daemon=True)
        self.listen_thread.start()
        self.spawn(self.forever("换钥匙", self.rotate_daily()))
        self.spawn(self.forever("清传到一半的文件", self.uploads_gc()))
        log.info("入口起来了：网关钥匙 %s", [k.id for k in self.keys.ohttp])

    async def shutdown(self) -> None:
        self.pair_socket.close()
        for t in list(self.tasks):
            t.cancel()
        self.stopping.set()
        await asyncio.to_thread(self.listen_thread.join)
        self.quick.shutdown(wait=False)
        self.quick_pool.close()
        self.pool.close()
        self.lock.close()

    def quickly(self, fn: Callable, *args) -> asyncio.Future:
        """不能排队的几样：验签查设备、防重放、回答以前再查一次设备。别的活（等数据库的锁、文件落盘）占满了默认的线程池也不挡它们；
        用的数据库连接也是另外的（quick_pool）。"""
        return asyncio.get_running_loop().run_in_executor(self.quick, fn, *args)

    def spawn(self, coro) -> asyncio.Task:
        """后台任务。出错了记一行（一直跑的循环另由 forever() 管：出错就退出）。"""
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self._reap)
        return task

    def _reap(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and (e := task.exception()) is not None:
            log.error("入口的后台任务出错：%s", where(e))

    async def forever(self, name: str, coro) -> None:
        """一直跑的后台循环：出错记一行（不记内容），整个进程退出。"""
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.error("后台循环“%s”出错，退出：%s", name, where(e))
            self.die()

    # ───────────── 外层（第 1.6 节第 1–9 步）─────────────

    async def request(self, scope, receive, send) -> None:
        t0, what = time.monotonic(), "（信封不对）"
        try:
            caller, plaintext, hctx, enc = await self.outer(scope, receive)
        except Outer as e:
            await plain(send, e.status, e.problem)
            log.info("外层 %d：%s", e.status, e)
            return
        except Exception as e:  # noqa: BLE001 —— 验签的时候出错（例如数据库连不上）：没解开信封，只能回外层的状态码
            log.error("外层出错：%s", where(e))
            await plain(send, 503)
            return
        try:
            env = _envelope(plaintext)
            what, parts = _route(caller, env)
            if caller.keyid != "pair":                                                  # 10
                await self.quickly(self._seen, caller.keyid)
            status, body = await getattr(self, f"do_{what}")(caller, env["body"], *parts)
        except Api as e:
            status, body = e.status, e.body
        except Exception as e:  # noqa: BLE001
            log.error("入口出错：%s %s：%s", caller.keyid, what, where(e))
            status, body = 500, {"error": "internal", "detail": "入口出错，原因在 Mac 上入口的日志里"}
        try:        # 办的时候吊销了的，办成没办成都不告诉它；查不了就当不知道，也不给
            outside = 401 if caller.keyid != "pair" and await self.quickly(self._known, caller.keyid) is None else None
        except Exception as e:  # noqa: BLE001
            log.error("回答以前查不了设备：%s", where(e))
            outside = 503
        if outside:
            await plain(send, outside)
        else:
            await answer(send, hctx, enc, status, body)
        log.info("%s %s → %s，%d 毫秒", caller.keyid, what, outside or status, (time.monotonic() - t0) * 1000)

    async def outer(self, scope, receive) -> tuple[Caller, bytes, object, bytes]:
        """第 1–9 步。返回（调用方，解开的明文，HPKE 上下文，enc）；不过就抛 Outer。
        正文可以拖着不发完：最多等到时间窗的头（配对请求不用验签就占着一条连接）；设备吊销没有，收全了再查一次（第 8 步）。"""
        if scope["method"] != "POST" or scope["path"] != "/lh":
            raise Outer(404, "没有这个地址")
        hs: dict[bytes, list[bytes]] = {}
        for k, v in scope["headers"]:
            hs.setdefault(k, []).append(v)
        if hs.get(b"content-type") != [wire.REQ_TYPE.encode()]:
            raise Outer(415, "Content-Type 不对")
        if b"content-length" in hs and int(hs[b"content-length"][0]) > wire.MAX_BODY:
            raise Outer(413, "正文超过 1 MiB")
        found = []
        for name, rx in ((b"content-digest", wire.DIGEST_RE), (b"signature-input", wire.INPUT_RE),
                         (b"signature", wire.SIG_RE)):
            vs = hs.get(name, [])
            m = rx.fullmatch(vs[0].decode("latin-1")) if len(vs) == 1 else None
            if m is None:
                raise Outer(401, f"{name.decode()} 缺了、重复或不合格式")
            found.append(m)
        digest, sig_input, signature = found
        created, keyid = int(sig_input[1]), sig_input[2]
        device = await self.quickly(self._known, keyid)                                  # 3
        if device is None:
            raise Outer(401, "没有可用的配对码" if keyid == "pair" else f"不认识或已吊销：{keyid}")
        if abs(created - self.clock()) > WINDOW:                                         # 4
            raise Outer(400, f"时间差 {created - self.clock():.0f} 秒", "date")
        base, sig = wire.signature_base(digest[0], sig_input[0]), wire.unb64(signature[1])
        if keyid != "pair":                                                             # 5
            try:
                wire.verify(bytes(device["sign_pub"]), base, sig)
            except InvalidSignature:
                raise Outer(401, f"签名不对：{keyid}") from None
        try:                                                                            # 6
            body = await asyncio.wait_for(read_body(receive), created + WINDOW - self.clock())
        except TimeoutError:
            raise Outer(408, "正文到了时间窗的头还没收完") from None
        if body is None:
            raise Outer(413, "正文超过 1 MiB")
        if hashlib.sha256(body).digest() != wire.unb64(digest[1]):
            raise Outer(401, "Content-Digest 对不上")
        n = len(body) - wire.REQ_HEAD - 16                                              # 7
        if n <= 0 or n % wire.REQ_BLOCK or body[72] != 0:
            raise Outer(400, "正文的格式不对")
        key_id, ids = wire.request_ids(body)
        key = self.keys.gateway(key_id)
        if ids != wire.LH1 or key is None:
            raise Outer(400, f"钥匙 {key_id} 不在用，或算法不对", "ohttp-key")
        self._in_time(created)                                                          # 8
        if why := await self.quickly(self._admit, keyid, hashlib.sha256(body[7:72]).digest()):
            raise Outer(401, f"{why}：{keyid}")
        self._in_time(created)      # 记下以前等过数据库：上一次的那一行可能刚过期删了
        try:                                                                            # 9
            plaintext, hctx, enc = wire.open_request(body, KEMKey.from_pyca_cryptography_key(key.sk))
        except (wire.Open, ValueError, IndexError):
            raise Outer(400, "解不开") from None
        return Caller(keyid, device.get("platform"), base, sig), plaintext, hctx, enc

    def _in_time(self, created: int) -> None:
        """头来的时候在时间窗里，正文收全时已经过了。不回 #date：设备的钟没有不对。"""
        if abs(created - self.clock()) > WINDOW:
            raise Outer(408, "正文收得太慢，过了时间窗")

    def _known(self, keyid: str) -> dict | None:
        with self.quick_pool.connection() as conn:
            return self._device(conn, keyid)

    @staticmethod
    def _device(conn, keyid: str) -> dict | None:
        """配好的、没吊销的设备；配对请求：有没有能用的配对码。没有就是 None。"""
        if keyid == "pair":
            ok = conn.execute("SELECT 1 FROM pair_codes WHERE used_at IS NULL AND expires_at > now()"
                              " AND %s = ANY(scopes) LIMIT 1", (pairing.SCOPE,)).fetchone()
            return {} if ok else None
        return conn.execute("SELECT platform, sign_pub FROM devices WHERE device_id = %s AND revoked_at IS NULL"
                            " AND sign_pub IS NOT NULL", (keyid,)).fetchone()

    def _admit(self, keyid: str, enc_sha: bytes) -> str | None:
        """设备还在、没见过这个请求：记下，返回 None；不然返回为什么不收。记的是入口的钟，和时间差用同一个。
        INSERT … ON CONFLICT DO NOTHING：同时到的两份也只有一份插得进去。"""
        now = self.clock()
        with self.quick_pool.connection() as conn, conn.transaction():
            if self._device(conn, keyid) is None:
                return "正文收全以前吊销了，或配对码用掉了"
            conn.execute("DELETE FROM seen_requests WHERE seen_at < to_timestamp(%s)", (now - SEEN,))
            if not conn.execute("INSERT INTO seen_requests (enc_sha256, seen_at) VALUES (%s, to_timestamp(%s)) ON CONFLICT DO NOTHING",
                                (enc_sha, now)).rowcount:
                return "重放"
        return None

    def _seen(self, device_id: str) -> None:
        with self.quick_pool.connection() as conn:
            conn.execute("UPDATE devices SET last_seen_at = now() WHERE device_id = %s", (device_id,))

    # ───────────── 配对、hello ─────────────

    async def do_pair(self, caller: Caller, body: dict) -> tuple[int, dict]:
        """push_pub（装着的 iPhone 版还会带）不看、不存：推送去掉了。"""
        code, name, platform = body.get("code"), body.get("name"), body.get("platform")
        versions = (body.get("app_version"), body.get("os_version"))
        if not (body.keys() <= {"code", "name", "platform", "app_version", "os_version", "sign_pub", "push_pub"}
                and _str(code) and _str(name) and 0 < len(name) <= 200
                and isinstance(platform, str) and platform in ACCEPTS and all(_str(v) for v in versions)):
            raise Api(400, "bad_request", "code、name、platform（ios / macos）、app_version、os_version 缺了或格式不对")
        sign_pub = _pub(body.get("sign_pub"))
        if sign_pub is None:
            raise Api(400, "bad_request", "公钥格式不对：sign_pub 是 base64 的 65 字节 P-256 公钥")
        return 201, await asyncio.to_thread(self._pair, caller, code, name, platform, sign_pub, *versions)

    def _pair(self, caller: Caller, code: str, name: str, platform: str, sign_pub: bytes, app_version: str, os_version: str) -> dict:
        h = ingest.sha256_hex(code.strip().encode())
        with self.pool.connection() as conn:
            with conn.transaction():
                if conn.execute("SELECT 1 FROM pair_codes WHERE code_sha256 = %s AND used_at IS NULL AND expires_at > now()"
                                " AND %s = ANY(scopes) FOR UPDATE", (h, pairing.SCOPE)).fetchone():
                    try:
                        wire.verify(sign_pub, caller.base, caller.sig)
                    except InvalidSignature:
                        raise Api(400, "bad_request", "外层签名和请求里的 sign_pub 对不上") from None
                    device_id = "dev_" + secrets.token_hex(8)
                    conn.execute("UPDATE pair_codes SET used_at = now() WHERE code_sha256 = %s", (h,))
                    conn.execute("INSERT INTO devices (device_id, name, platform, sign_pub, last_seen_at, app_version, os_version)"
                                 " VALUES (%s, %s, %s, %s, now(), %s, %s)",
                                 (device_id, name, platform, sign_pub, app_version, os_version))
                    log.info("配对了一台新设备：%s（%s）", device_id, platform)
                    return {"device_id": device_id, "server_time_ms": now_ms(), "protocol": 1}
            with self.code_lock:
                self.wrong_codes += 1
                burn = self.wrong_codes >= WRONG_CODES
                if burn:
                    self.wrong_codes = 0
            if burn:
                conn.execute("UPDATE pair_codes SET expires_at = now() WHERE used_at IS NULL AND expires_at > now()"
                             " AND %s = ANY(scopes)", (pairing.SCOPE,))
                log.warning("配对码错了 %d 次：作废了所有没用的码", WRONG_CODES)
        raise Api(403, "bad_code", "配对码不对、过期、用过或已作废：在 Mac 上重新生成二维码再扫")

    async def do_hello(self, caller: Caller, body: dict) -> tuple[int, dict]:
        app_version, os_version = body.get("app_version"), body.get("os_version")
        if not (body.keys() == {"app_version", "os_version"} and _str(app_version) and _str(os_version)):
            raise Api(400, "bad_request", "app_version、os_version 要字符串")

        def save() -> None:
            with self.pool.connection() as conn:
                conn.execute("UPDATE devices SET app_version = %s, os_version = %s WHERE device_id = %s",
                             (app_version, os_version, caller.keyid))
        await asyncio.to_thread(save)
        return 200, {"device_id": caller.keyid, "protocols": [1], "server_version": __version__, "server_time_ms": now_ms(),
                     "ohttp_keys": wire.b64(self.keys.ohttp_keys())}

    # ───────────── 传录音 ─────────────

    async def do_held(self, caller: Caller, body: dict) -> tuple[int, dict]:
        _voice_only(caller)
        shas = body.get("sha256")
        if set(body) != {"sha256"} or not (isinstance(shas, list) and len(shas) <= uploads.MAX_HELD and all(
                isinstance(s, str) and uploads.SHA.fullmatch(s) for s in shas)):
            raise Api(400, "bad_request", f'body 写成 {{"sha256":[指纹, …]}}，指纹是 64 位小写十六进制，最多 {uploads.MAX_HELD} 个')

        def held() -> dict:
            with self.pool.connection() as conn:
                return uploads.held(conn, self.blobs, caller.keyid, shas)
        return 200, await self._files(held)

    @staticmethod
    async def _files(fn: Callable, *args):
        """要用到 uploads.py 的一样活，在线程里做。它不收、不答的（uploads.Refused）放进回答。"""
        try:
            return await asyncio.to_thread(fn, *args)
        except uploads.Refused as e:
            raise Api(e.status, e.error, e.detail, **e.extra) from None

    async def do_blob(self, caller: Caller, body: dict, sha: str) -> tuple[int, dict]:
        _voice_only(caller)
        offset, size, data = body.get("offset"), body.get("size"), body.get("data")
        if "source" not in body:        # 不答 400：旧的 App 把 400 当成录音坏了，放进隔离区就不再传
            raise Api(426, "upgrade_required", "这个 App 太旧，没说文件是哪个来源的：什么都没存，录音留在手机上，App 升级以后接着传")
        if (body["source"], body.get("mime")) != (uploads.SOURCE, uploads.MIME):
            raise Api(400, "bad_request", f"只收口述备忘的录音：source 是 {uploads.SOURCE}，mime 是 {uploads.MIME}")
        if not (set(body) <= {"offset", "size", "mime", "data", "source"} and _int(size, 1, 1 << 62) and _int(offset, 0, 1 << 62)
                and isinstance(data, str)):
            raise Api(400, "bad_request", "offset、size 是整数，data 是 base64 的字符串")
        if size > uploads.MAX_FILE:
            raise Api(413, "too_large", f"一个文件最多 {uploads.MAX_FILE} 字节")
        if len(data) > (uploads.CHUNK + 2) // 3 * 4:
            raise Api(413, "too_large", f"一块最多 {uploads.CHUNK} 字节")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:                           # binascii.Error 是它的子类；不是 ASCII 的字符串直接是 ValueError
            raise Api(400, "bad_request", "data 不是标准的 base64（带补齐的 =，不换行）") from None
        if len(raw) > uploads.CHUNK:                 # 上面按 base64 的长度挡，会多放进来一个字节
            raise Api(413, "too_large", f"一块最多 {uploads.CHUNK} 字节")
        if not raw or offset + len(raw) > size:
            raise Api(400, "bad_request", "data 是空的，或者 offset 加上这一块超过了 size")
        return await self._files(uploads.chunk, self.pool, self.blobs, caller.keyid, sha, offset, size, raw)

    # ───────────── 在 Mac 上彻底删了没有 ─────────────

    async def do_memos(self, caller: Caller, body: dict) -> tuple[int, dict]:
        """只列问到的里面彻底删了的：设备照它删掉自己留着的那一份。没有内容，别的怎么样、有没有，都不说（uploads.erased）；不在回答里不说明还在。
        不写 kind 的是以前的 iPhone 版，问的是录音。来源不由它说：照配对时的平台和种类定。"""
        kind, ids = body.get("kind", capture.VOICE), body.get("ext_ids")
        if not {"ext_ids"} <= set(body) <= {"kind", "ext_ids"} or kind not in ERASABLE or not (
                isinstance(ids, list) and 1 <= len(ids) <= uploads.MAX_IDS and all(
                    isinstance(x, str) and uploads.UUID.fullmatch(x) for x in ids) and len(set(ids)) == len(ids)):
            raise Api(400, "bad_request", f'body 写成 {{"kind":种类,"ext_ids":[编号, …]}}：种类是 {"、".join(ERASABLE)} 之一，'
                                          f"编号是小写的 UUID，1–{uploads.MAX_IDS} 个，不重复")
        source = next((s for s in ACCEPTS.get(caller.platform or "", ()) if (s, kind) in capture.PAIRS), None)
        if source is None:
            raise Api(403, "forbidden", "这台设备不送这个种类")

        def erased() -> list[str]:
            with self.pool.connection() as conn:
                return uploads.erased(conn, caller.keyid, source, kind, ids)
        return 200, {"memos": [{"ext_id": x, "status": "erased"} for x in await self._files(erased)]}

    # ───────────── 送记录 ─────────────

    async def do_batches(self, caller: Caller, body: dict) -> tuple[int, dict]:
        records = body.get("records")
        if set(body) != {"records"} or not isinstance(records, list):
            raise Api(422, "bad_batch", 'body 写成 {"records":[记录, …]}')
        return 200, await self._files(self._batch, caller, records)

    def _batch(self, caller: Caller, records: list) -> dict:
        """每一条先只看它自己（refusal），都对了，有录音的看准不准、文件传好没有、是不是晚到（uploads.settle），再一条一行交给 ingest.append_batch，
        记在这台设备名下：准不准、设备还在不在、编号和总账合不合，它拿着收件的锁再查一遍。不收批次头：没有书签。
        引用的录音（blobs）要这台设备自己先传好：没有的、不是它的都回 409 missing_blobs，这批什么都不收。
        有一条不对的回 422，这批什么都不收，bad 里写是第几条（App 找出来挪进隔离区）；别的错原样抛（App 留着重送）。
        晚到的录音不交给 ingest，算在 refused 里。看完到存完不放 batch_lock：不然标记和录音同时到，录音会当成对不上的回 422，手机一直留着。"""
        sources = ACCEPTS.get(caller.platform or "", ())
        if bad := [{"line": n, "error": why} for n, r in enumerate(records, 1) if (why := refusal(r, sources))]:
            raise _bad_batch(bad)
        rows = list(enumerate(records, 1))
        voices = [(n, r) for n, r in rows if r["source"] == uploads.SOURCE]
        with self.batch_lock, self.pool.connection() as conn:
            late, missing = uploads.settle(conn, self.blobs, caller.keyid, {r["source"] for r in records}, voices) if voices else (set(), [])
            if missing:
                raise self._missing(missing)
            rows = [(n, r) for n, r in rows if n not in late]
            out = self._append(conn, caller, rows) if rows or not late else {"records": 0, "new": 0, "same": 0, "refused": 0}
        out = {**out, "records": out["records"] + len(late), "refused": out["refused"] + len(late)}
        log.info("收到一批采集：%d 条，新的 %d 条，拒收 %d 条", out["records"], out["new"], out["refused"])
        return out

    @staticmethod
    def _missing(shas: list[str]) -> Api:
        return Api(409, "missing_blobs", f"引用的 {len(shas)} 个文件还没传全：传完再送这一批", missing=shas)

    def _append(self, conn, caller: Caller, rows: list[tuple[int, dict]]) -> dict:
        """交给 ingest。它说的原因不转给设备，只说是第几条：里面分得出编号是别的设备用着，还是内容不一样。吊销了的设备它也不收，那句回答由 request 挡下。"""
        raw = b"".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass") + b"\n" for _, r in rows)
        try:
            out = ingest.append_batch(conn, self.blobs, caller.keyid, ingest.sha256_hex(raw), raw, self.s.max_batch_bytes, header=False)
        except ingest.BatchError as e:
            raise _bad_batch([{"line": rows[b["line"] - 1][0], "error": "和已经收下的对不上，或者存不下"} for b in e.bad]) from None
        except ingest.MissingBlobs as e:
            raise self._missing(e.missing) from None
        except authorization.NotAuthorized as e:
            raise Api(403, "not_authorized", "你没有允许采集、保留这一批里的来源：这一批什么都没存", denied=e.body()["denied"]) from None
        uploads.referenced(conn)
        return {k: out[k] for k in ("records", "new", "same", "refused")}

    # ───────────── 后台：清文件、换钥匙、吊销 ─────────────

    async def uploads_gc(self) -> None:
        """启动时和之后每小时：清掉没下文的文件，传到一半的、传完了没有记录引用的（uploads.gc）。"""
        while True:
            await asyncio.to_thread(uploads.gc, self.pool, self.blobs)
            await asyncio.sleep(3600)

    async def rotate_daily(self) -> None:
        while True:
            await asyncio.sleep(86400)
            await asyncio.to_thread(self.keys.rotate)

    def listen(self) -> None:
        """后台线程：等命令行经数据库发来的通知，交给事件循环。连接断了（数据库重启）：整个进程退出。"""
        try:
            with psycopg.connect(self.s.dsn, autocommit=True) as conn:
                conn.execute("LISTEN local_helper_secretary")
                while not self.stopping.is_set():
                    for n in conn.notifies(timeout=1.0):
                        self.loop.call_soon_threadsafe(self.notified, n.payload)
        except Exception as e:  # noqa: BLE001
            log.error("等数据库通知的连接断了，退出：%s", where(e))
            self.die()

    def notified(self, payload: str) -> None:
        if payload == "revoke":         # 回答不靠这个通知挡（request），这里只是马上清它没用上的文件
            self.spawn(asyncio.to_thread(uploads.gc, self.pool, self.blobs))
        elif payload == "keys":
            self.keys.load()
            log.info("重新读了钥匙：网关钥匙 %s", [k.id for k in self.keys.ohttp])


def create_app() -> Entrance:
    """uvicorn --factory 用：照环境变量起。"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    threading.excepthook = lambda a: log.error("后台线程 %s 出错：%s", a.thread and a.thread.name, where(a.exc_value))
    return Entrance(Settings.from_env())
