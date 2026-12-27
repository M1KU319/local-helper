"""入口：秘书 App 连的就是它（协议 docs/秘书接口.md；怎么起、有哪些命令见 docs/秘书后台.md）。

只有 POST /lh 一个路由，只听 127.0.0.1:8091：iPhone 经 Cloudflare 隧道进来，Mac 版 App 直接连。
另听一个 Unix 套接字 pair.sock，只做一件事：给同一台 Mac 上的 App 一份配对的内容（pairing.py）。
起：uvicorn --factory local_helper.secretary.server:create_app --host 127.0.0.1 --port 8091 --no-access-log --lifespan on

一个请求，按第 1.6 节的顺序（第 1–5 步不读正文，第 1–8 步不解密）：外层检查 → 解密 → 信封里的方法和路径 → 21 个接口之一
→ 回答分块加密传回：第 0 块（状态行，流式接口连同 accepted）马上发，之后每 250 毫秒最多一块。
第 9 步解密之前的错是外层错误（没加密）；之后的错放在加密回答里。

一轮回答（POST /v1/messages）：入口定好轮次、写下你的消息，在后台线程里跑秘书网关（Gateway.ask），和连接无关。
事件按 n 编号留在内存里，到这一轮结束后 10 分钟；断线后用 …/events 接着收。相邻的 delta 每 250 毫秒合成一个、只占一个 n。
发起的那台设备在 done 之前断了，给 iPhone 推一条。
点停止（cancel）：马上断开这一轮正在等的本地模型、云端请求（abort.py），网关记好 failed / cancelled 就回。
吊销、换钥匙、测试推送、马上跑一次心跳经数据库通知（local_helper_secretary）从命令行传过来；新记录的通知（local_helper_records）叫醒长轮询和提醒。
到点的提醒：入口盯着 chat_reminders（投影器 chat），明说的（origin asked）、听出来的（heard）到点写一条主动消息、推送。
主动（docs/秘书后台.md）：一轮里筛明说的提醒（asked.py），答完找推断的跟进（followups.py），心跳每 30 分钟（heartbeat.py）；
判断哪些名字是隐私另有一个循环，有东西会发出这台 Mac、本地模型空着就判，词典文件也由它看着（names.step）；记住的事里的名字由另一个后台任务补（fills）。
启动时：先拿一把数据库的咨询锁（同一个库只能有一个入口，拿不到就退出）；没有钥匙就生成，每天查一次换钥匙；
上次没答完的轮次补写一版 failed（interrupted）；他点了“发”、还没答完的写上断了，不补发，卡片回到可以再点的样子（consent.restarted）；重答有了结果、还没告诉他入口就停了的，接着告诉（consent.untold）。
启动里哪一步出错都退出（数据库还没起来也是），launchd 过 10 秒再拉起来。
手机传文件（第 3.7 节）：分块传、断了接着传；传到一半一天没下文的、传完一天没有记录引用的，每小时清一次，吊销设备时马上清（uploads.py）。
一直跑的后台循环（LISTEN、提醒、心跳、换钥匙、清传到一半的文件）出错：记一行，整个进程退出，launchd 把它重新拉起来。
日志只记异常的类型和出在哪一行，不记内容（详细的错误在总账的留底里）。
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
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import psycopg
from cryptography.exceptions import InvalidSignature
from pyhpke import KEMKey

from .. import __version__, erase, gateway, ingest, query
from ..abort import Abort, Cancelled
from ..blobstore import BlobStore
from ..client import storable
from ..cloud import make_cloud
from ..config import Settings
from ..db import make_pool
from .. import runtime, sensitive
from ..contracts import HISTORY, Choice, Conflict, Plan, Remember
from ..embedder import make_embedder
from ..errors import where
from ..projections import Ctx, run_all
from ..projections.chat import ChatProjector
from ..projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from ..projections.errand import SOURCE as ERRAND_SOURCE
from ..inference import BadAnswer, ContextLimit, CutOff, Interrupted, ModelChoiceUnreadable, ModelUnavailable, Rejected, Silent, TooLong, asking
from ..vision import make_vision
from . import (AUDIT_ASKED, AUDIT_CORRECT, AUDIT_INFERRED, AUDIT_REMEMBER, CONVERSATION, DECISION, GATEWAY, INBOX, INBOX_TITLE,
               LEARN, MESSAGE, PROACTIVE, REMINDER, SERVER, SOURCE, again, authority, batches, changes, checklist, consent, correct, corrections, decisions, errands,
               followups, heartbeat, inputs, kept, kernel, learn, ledger, memory, memos, names, pairing, receipts, retime, steps, told, uploads, when, wire)
from .keys import Keys
from .push import Pusher, make_apns

log = logging.getLogger("local_helper.secretary")

WINDOW = 60            # created 和入口的时间最多差几秒
PACE = 0.25            # 每 250 毫秒最多写一块
PING = 15.0            # 15 秒没有别的事件就发一个 ping
KEEP = 600.0           # 一轮结束后事件在内存里留 10 分钟
SEEN = 2 * WINDOW      # 防重放表留多久：设备的钟快到头（+WINDOW）的请求，过这么久才出时间窗；再晚来的由时间差挡（outer 第 8 步）
WRONG_CODES = 5        # 配对码错几次就作废所有没用的码
MAX_TEXT = 20_000
MAX_RUNNING = 4        # 同时在跑的轮次最多几轮：本地模型一次只跑一个请求，多了只是花云端的钱
QUICK = 4              # 不能排队的几样活另有几个线程、几条数据库连接（Entrance.quickly）
ONE_ENTRANCE = 727275  # 咨询锁：同一个库只能有一个入口（LEDGER_LOCK 是 727274）
END = ("done", "error")
MATERIAL = "material_erased"
ERASED = {"erased": "这个对话（或这一轮）已经彻底删了", MATERIAL: "用到的一样资料刚彻底删了，这一轮没答完。可以再问一遍"}   # 回答到一半有东西彻底删了：代号和给他看的话
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
PROBLEM = "https://iana.org/assignments/http-problem-types#"
HEADERS = [(b"content-type", wire.RES_TYPE.encode()), (b"incremental", b"?1"),
           (b"cache-control", b"no-store, no-transform")]
ROUTES = [(m, re.compile(p), name) for m, p, name in (
    ("POST", r"/v1/pair", "pair"),
    ("POST", r"/v1/hello", "hello"),
    ("GET", r"/v1/sync", "sync"),
    ("POST", r"/v1/messages", "messages"),
    ("GET", rf"/v1/conversations/({UUID})/turns/([1-9][0-9]{{0,8}})/events", "events"),
    ("POST", rf"/v1/conversations/({UUID})/turns/([1-9][0-9]{{0,8}})/cancel", "cancel"),
    ("GET", rf"/v1/conversations/({UUID})/turns/([1-9][0-9]{{0,8}})", "turn"),
    ("GET", rf"/v1/messages/({UUID}(?:/[1-9][0-9]{{0,8}})?)/banner", "banner"),
    ("PUT", r"/v1/push-token", "push_token"),
    ("PATCH", r"/v1/reminders/([0-9A-Za-z_-]{1,64})", "reminder"),
    ("POST", r"/v1/batches", "batches"),
    ("POST", r"/v1/blobs/held", "held"),
    ("PUT", r"/v1/blobs/sha256:([0-9a-f]{64})", "blob"),
    ("POST", r"/v1/memos", "memos"),
    ("GET", r"/v1/decisions", "decisions"),
    ("GET", r"/v1/memory", "memory"),
    ("POST", r"/v1/memory", "memory_add"),
    ("PATCH", r"/v1/memory/([fh][0-9]{1,9})", "memory_change"),
    ("PATCH", rf"/v1/corrections/({UUID})", "correction"),
    ("PATCH", rf"/v1/learn/({UUID})", "learn"),
    ("GET", r"/v1/consent", "consent"),
    ("PUT", r"/v1/consent/([a-z_]{1,32})", "consent_change"),
)]
LEFT_DAYS = 7          # 答完以后没做完的收尾，补做几天以内的
LEFT_WAIT = 60.0       # 补的时候本地模型连不上，过几秒再来
HEARD = 10.0           # 一轮有了结果，发起的设备还连着：等它这么久，看它收到了没有
LATE = 5 * 60_000      # 到点的提醒晚了这么久才发出来（入口停过、数据库断过）：写上原定的时刻
MAX_REASON = 200
ONE_LINE = f"line 是一行，最多 {memory.MAX_LINE} 字"
_UNSET = object()


class Outer(Exception):
    """外层错误（第 1.7 节）：没加密的状态码，可能是假的。problem：date 或 ohttp-key。"""

    def __init__(self, status: int, why: str, problem: str | None = None):
        super().__init__(why)
        self.status, self.problem = status, problem


class Api(Exception):
    """里面的错误（第 3.5 节），放在加密回答里：状态行 + {"error", "detail", …}。"""

    def __init__(self, status: int, error: str, detail: str, **extra):
        super().__init__(detail)
        self.status, self.body = status, {"error": error, "detail": detail, **extra}


class Listener:
    """一个正在办的请求，从验过签名到答完。流式回答、接着收、长轮询在等的时候，有新东西、断了、吊销了都会叫醒它。
    吊销了（revoked）：它的回答不再发（Reply.write）。poll：在长轮询，来了新记录就叫醒。"""

    def __init__(self):
        self.device_id: str | None = None
        self.poll = False
        self.wake = asyncio.Event()
        self.gone = self.revoked = False


@dataclass
class Caller:
    keyid: str                  # 设备编号；配对请求是 pair
    platform: str | None        # ios / macos；配对请求是 None
    base: str                   # 签名底稿：配对请求在第 9 步用请求里的 sign_pub 验
    sig: bytes
    lis: Listener


class Run:
    """跑着的（或结束不到 10 分钟的）一轮。events 是封好的事件（带 n），pending 是还没到 250 毫秒、等着合并的。"""

    def __init__(self, conversation: str, turn: int, device_id: str, message_id: str, text: str, accepted: dict,
                 tz: str, t_ms: int, scope: dict | None = None):
        self.message = inputs.read(text, scope)
        self.conversation, self.turn, self.device_id, self.message_id, self.text = (
            conversation, turn, device_id, message_id, text)
        self.tz, self.t_ms = tz, t_ms                    # 消息的时区和他说这句话的时刻（_accept）：提醒的时间按它们算
        self.events: list[dict] = [{"n": 0, **accepted}]
        self.pending: list[dict] = []
        self.listeners: set[Listener] = set()
        self.abort = Abort()
        self.end: dict | None = None
        self.ended = asyncio.Event()
        self.sealed_at = time.monotonic()
        self.timer: asyncio.TimerHandle | None = None

    @property
    def closed(self) -> bool:
        """结尾的 done 或 error 已经封好。"""
        return self.events[-1]["type"] in END

    def add(self, ev: dict) -> None:
        self.pending.append(ev)
        if self.timer is None:
            self.timer = asyncio.get_running_loop().call_later(
                max(0.0, self.sealed_at + PACE - time.monotonic()), self.seal)

    def seal(self) -> None:
        """攒下的事件按顺序编号；相邻的 delta 合成一个，只占一个 n。"""
        self.timer = None
        batch: list[dict] = []
        for ev in self.pending:
            if ev["type"] == "delta" and batch and batch[-1]["type"] == "delta":
                batch[-1] = {**batch[-1], "text": batch[-1]["text"] + ev["text"]}
            else:
                batch.append(ev)
        self.pending = []
        for ev in batch:
            self.events.append({"n": len(self.events), **ev})
        self.sealed_at = time.monotonic()
        for lis in self.listeners:
            lis.wake.set()


class Reply:
    """加密的回答：nonce ‖ 块 …；每 250 毫秒最多写一次，一块明文最多 16384 字节，最后一块明文为空。
    设备吊销了就断开，办出来的结果也不给它。"""

    def __init__(self, send, hctx, enc: bytes, lis: Listener):
        self.send, self.lis = send, lis
        self.sealer = wire.ResponseSealer(hctx, enc)
        self.started = self.finished = False
        self.last = 0.0
        self.status: int | None = None

    async def pace(self) -> None:
        if self.started and (wait := self.last + PACE - time.monotonic()) > 0:
            await asyncio.sleep(wait)

    async def write(self, lines: list[bytes], *, final: bool = False) -> None:
        await self.pace()
        if self.lis.revoked:
            return await self.cut()
        out = bytearray()
        if not self.started:
            await self.send({"type": "http.response.start", "status": 200, "headers": HEADERS})
            out += self.sealer.nonce_bytes
            self.started = True
        data = b"".join(lines)
        for i in range(0, len(data), wire.CHUNK_MAX):
            out += self.sealer.chunk(data[i:i + wire.CHUNK_MAX])
        if final:
            out += self.sealer.final()
            self.finished = True
        self.last = time.monotonic()
        await self.send({"type": "http.response.body", "body": bytes(out), "more_body": not final})

    async def answer(self, status: int, obj: dict) -> None:
        """普通接口：状态行 + 一个对象，一次写完。"""
        self.status = status
        await self.write([wire.line({"status": status}), wire.line(obj)], final=True)

    async def cut(self) -> None:
        """吊销：还没开始回答就回外层 401；已经在传就不发最后一块直接结束。"""
        if not self.started:
            self.status = 401
            await plain(self.send, 401)
        else:
            await self.send({"type": "http.response.body", "body": b"", "more_body": False})
        self.finished = True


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
    return isinstance(v, str) and storable(v) == v


def _line(v) -> str | None:
    """你在 App 里写的一句，去掉两头的空白；空的、不止一行的（和读文件一样的分法）、超过 MAX_LINE 字的：None。"""
    s = v.strip() if _str(v) else ""
    return s if len(s.splitlines()) == 1 and len(s) <= memory.MAX_LINE else None


def from_phone(source: str, kind: str) -> str | None:
    """手机采集的一条（第 3.6 节）收不收这个来源、种类；不收：为什么。"""
    if not source.startswith("iphone:"):
        return f"来源 {source!r} 不收，这里只收 iphone: 开头的"
    if ingest.local_only(source, kind) or kind.startswith("audit."):
        return f"种类 {kind!r} 只能由这台 Mac 自己写"
    return None


def _at(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def _loop_error(_loop, context: dict) -> None:
    """事件循环里没人接的出错。asyncio 自己的写法带着回调的参数和异常的内容，不用它的。"""
    e = context.get("exception")
    log.error("事件循环里出错：%s", where(e) if e else context["message"])


def banner_title(reason: str) -> str:
    """秘书主动说的一条，横幅上的标题（手机上的推送、Mac 上弹的）。"""
    return "提醒" if reason == "reminder" else "秘书"


def _exit() -> None:
    """后台循环坏了：整个进程退出，launchd 重新拉起来（KeepAlive）。"""
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1)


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
        env = json.loads(plaintext.decode("utf-8"))
    except ValueError:
        raise Api(400, "bad_request", "信封不是合法的 JSON") from None
    if not (isinstance(env, dict) and isinstance(env.get("method"), str) and isinstance(env.get("path"), str)
            and isinstance(env.get("body"), dict)):
        raise Api(400, "bad_request", "信封要有 method、path（字符串）和 body（对象）")
    return env


class Entrance:
    """ASGI 应用。ctx、cloud、apns 不给就照 .env 建（测试换成假的本地模型、云端、APNs）；clock 是入口的钟（秒）。
    测试另换的：now（主动这部分的钟：时段、名额、跟进到点，带这台 Mac 的时区）、beat（心跳间隔，秒）、
    working（常驻任务在不在干活）、die（后台循环坏了时怎么退出）、judging（判断名字的循环跑不跑：测试关掉，自己调 names.step）。"""

    def __init__(self, settings: Settings, *, ctx: Ctx | None = None, cloud=_UNSET, apns=_UNSET, clock=time.time,
                 wait_429: float = 60.0, wait_5xx: float = 900.0,
                 now: Callable[[], datetime] = lambda: datetime.now().astimezone(), beat: float = heartbeat.BEAT,
                 working: Callable[[str], bool] = heartbeat.working, die: Callable[[], None] = _exit,
                 judging: bool = True, assistant: runtime.Assistant | None = None):
        self._assistant = assistant
        self.s, self.ctx, self.cloud, self.apns, self.clock = settings, ctx, cloud, apns, clock
        self.now, self.beat, self.working, self.die, self.judging_on = now, beat, working, die, judging
        self.waits = (wait_429, wait_5xx)
        self.keys = Keys(settings.secretary_dir)
        self.chat = ChatProjector()
        self.runs: dict[tuple[str, int], Run] = {}         # 内存里的每一轮（到结束后 10 分钟）
        self.running: dict[str, Run] = {}                  # 对话 → 正在跑的那一轮
        self.taking = 0                                    # 占了名额、还在收的几句（_take）
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.listeners: defaultdict[str, set[Listener]] = defaultdict(set)
        self.reminder_lock, self.code_lock = threading.Lock(), threading.Lock()
        self.quick = ThreadPoolExecutor(QUICK, thread_name_prefix="secretary-quick")
        self.wrong_codes = 0                                # 配对码错了几次（入口重启清零）
        self.stopping = threading.Event()
        self.tasks: set[asyncio.Task] = set()
        self.say_lock, self.fail_lock, self.beat_lock = threading.Lock(), threading.Lock(), threading.Lock()
        self.resending: set[tuple[str, int]] = set()          # 正在发给云端重答的那几轮
        self.resend_lock = threading.Lock()
        self.line_lock = threading.Lock()            # 认检查清单上的一行（consent.line）
        self.health = heartbeat.Health()
        self.model_down: tuple[datetime, str] | None = None   # 本地模型从什么时候起用不了、最近一次是为什么
        self.no_choice: datetime | None = None                # 在用哪个型号从什么时候起读不出来：这一阵没问过模型，它好没好不知道
        self.synced: dict[str, int] = {}                 # 每台设备上次来同步带的游标：这以前的它都收到了
        self.warming = False                                  # 向量模型正在热身
        self.unfilled = asyncio.Event()                       # 记住的事里可能有没填 values 的（fills）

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
            await self.http(scope, receive, send)

    async def startup(self) -> None:
        s = self.s
        self.loop = asyncio.get_running_loop()
        self.loop.set_exception_handler(_loop_error)
        self.started = self.now()
        self.lock = await asyncio.to_thread(psycopg.connect, s.dsn, autocommit=True)   # 一直拿着，进程退出才放
        if not self.lock.execute("SELECT pg_try_advisory_lock(%s) AS ok", (ONE_ENTRANCE,)).fetchone()[0]:
            log.error("这个库已经有一个入口在跑（咨询锁拿不到）：先停掉它（launchctl bootout …），或者换一个库")
            raise RuntimeError("已经有一个入口")
        self.pool, self.quick_pool = make_pool(s.dsn), make_pool(s.dsn, QUICK)
        if self.ctx is None:
            self.ctx = Ctx(blobs=BlobStore(s.blob_dir), embedder=make_embedder(s), vision=make_vision(s),
                           diary=Path(s.diary_dir))
        if self.cloud is _UNSET:
            self.cloud = make_cloud(s)
        if self.apns is _UNSET:
            self.apns = make_apns(s)
        if self.apns is None:
            log.info("没配 APNs（.env 里的 LOCAL_HELPER_APNS_…）：不发推送")
        self.pusher = Pusher(self.pool, self.ctx.blobs, self.keys, self.apns, s.max_batch_bytes, lambda: self.assistant,
                             wait_429=self.waits[0], wait_5xx=self.waits[1],
                             on_error=lambda e: self.spawn(asyncio.to_thread(self.job_error, "push", "发推送", e)))
        await asyncio.to_thread(self.keys.rotate)
        untold = await asyncio.to_thread(self.recover)
        left = await asyncio.to_thread(self.unfinished)
        for t in left:                                              # 没答完的几轮，做了什么先说（不用模型）：接着要告诉他的那一句照它写
            if t["status"] == "failed":
                await asyncio.to_thread(self.unanswered, t["conv"], t["turn"])
        rung = await asyncio.to_thread(self.pusher.unsent)         # 到点提醒的循环还没起：刚响的一条不会送两遍
        self.pair_socket = await pairing.listen(self.pool, s, self.keys)
        self.listen_thread = threading.Thread(target=self.listen, name="secretary-listen", daemon=True)
        self.listen_thread.start()
        for conv, turn in untold:
            self.spawn(self._tell(conv, turn, wait=True))
        for r in rung:
            p = r["p"]
            self.spawn(self.pusher.send("proactive", p["conversation_id"], p["message_id"], "提醒", p["summary"],
                                        (p["reminder_id"], p["rang_ms"]), r["got"]))
        self.spawn(self.forever("提醒", self.reminders()))
        self.spawn(self.forever("换钥匙", self.rotate_daily()))
        self.spawn(self.forever("心跳", self.heartbeats()))
        self.spawn(self.forever("清传到一半的文件", self.uploads_gc()))
        if self.assistant is not None:
            self.spawn(self.leftovers([t for t in left if t["status"] == "done"]))
            self.spawn(self.forever("筛口述备忘", self.memos()))
            self.spawn(self.forever("读办的事", self.errands()))
            self.spawn(self.forever("补记忆里的名字", self.fills()))
            if self.judging_on:
                self.spawn(self.forever("判断名字", self.judging()))
        log.info("入口起来了：网关钥匙 %s，推送发件钥匙 %s", [k.id for k in self.keys.ohttp], [k.id for k in self.keys.push])

    async def shutdown(self) -> None:
        self.pair_socket.close()
        for t in list(self.tasks):
            t.cancel()
        self.stopping.set()
        await asyncio.to_thread(self.listen_thread.join)
        if self.apns is not None:
            await self.apns.close()
        self.quick.shutdown(wait=False)
        self.quick_pool.close()
        self.pool.close()
        self.lock.close()

    def quickly(self, fn: Callable, *args) -> asyncio.Future:
        """不能排队的几样：验签查设备、防重放、断开吊销的、到点的提醒。别的活（等模型、等数据库的锁）占满了默认的线程池也不挡它们；
        前三样用的数据库连接也是另外的（quick_pool）。"""
        return asyncio.get_running_loop().run_in_executor(self.quick, fn, *args)

    def spawn(self, coro) -> asyncio.Task:
        """后台任务。出错了在“秘书”对话里说一句（一直跑的循环另由 forever() 管：出错就退出）。"""
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self._reap)
        return task

    def _reap(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and (e := task.exception()) is not None:
            self.loop.run_in_executor(None, self.job_error, "task", "入口的后台任务", e)

    # ───────────── 外层（第 1.6 节第 1–9 步）─────────────

    async def http(self, scope, receive, send) -> None:
        lis = Listener()
        try:
            await self.request(scope, receive, send, lis)
        finally:
            self.listeners[lis.device_id].discard(lis)

    async def request(self, scope, receive, send, lis: Listener) -> None:
        t0 = time.monotonic()
        try:
            caller, plaintext, hctx, enc = await self.outer(scope, receive, lis)
        except Outer as e:
            await plain(send, e.status, e.problem)
            log.info("外层 %d：%s", e.status, e)
            return
        except Exception as e:  # noqa: BLE001 —— 验签的时候出错（例如数据库连不上）：没解开信封，只能回外层的状态码
            log.error("外层出错：%s", where(e))
            await plain(send, 503)
            return
        reply, what = Reply(send, hctx, enc, lis), "（信封不对）"
        try:
            env = _envelope(plaintext)
            what = f"{env['method']} {env['path']}"
            await self.route(caller, env, reply, receive)
        except Api as e:
            await reply.answer(e.status, e.body)
        except Conflict as e:
            code = e.result.code
            if reply.started:
                await reply.cut()
            else:
                await reply.answer(403 if code in ("revoked", "forbidden", "unauthorized") else 409,
                                   {"error": code, "detail": "设备已撤销" if code == "revoked" else "操作未获授权或条件已改变",
                                    **e.result.evidence})
        except Exception as e:
            log.error("入口出错：%s %s：%s", caller.keyid, what, where(e))
            if reply.started:
                await reply.cut()
            else:
                await reply.answer(500, {"error": "internal", "detail": "入口出错，原因在 data/logs/secretary.log"})
        log.info("%s %s → %s，%d 毫秒", caller.keyid, what, reply.status or "客户端先断开了", (time.monotonic() - t0) * 1000)

    async def outer(self, scope, receive, lis: Listener) -> tuple[Caller, bytes, object, bytes]:
        """第 1–9 步。返回（调用方，解开的明文，HPKE 上下文，enc）；不过就抛 Outer。
        正文可以拖着不发完：最多等到时间窗的头（配对请求不用验签就占着一条连接）；设备吊销没有，收全了再查一次（第 8 步）；连接在那以前就登记（lis）：查过以后才吊销的，
        cut_revoked 一定找得到它。"""
        if scope["method"] != "POST" or scope["path"] != "/lh":
            raise Outer(404, f"{scope['method']} {scope['path']}")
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
        lis.device_id = keyid
        self.listeners[keyid].add(lis)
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
        return Caller(keyid, device.get("platform"), base, sig, lis), plaintext, hctx, enc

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
                              " AND 'chat' = ANY(scopes) LIMIT 1").fetchone()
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

    # ───────────── 里面（第 9、10 步和第 3 节）─────────────

    async def route(self, caller: Caller, env: dict, reply: Reply, receive) -> None:
        method, path, body = env["method"], env["path"], env["body"]
        if (caller.keyid == "pair") != (path == "/v1/pair"):
            raise Api(403, "forbidden", "配对请求只能调 /v1/pair；配好的设备不能再调 /v1/pair")
        for m, rx, name in ROUTES:
            if m == method and (match := rx.fullmatch(path)):
                break
        else:
            raise Api(404, "not_found", f"没有这个接口：{method} {path}")
        if caller.keyid != "pair":                                                      # 10
            await self.quickly(self._seen, caller.keyid)
        await getattr(self, f"do_{name}")(caller, reply, body, receive, *match.groups())

    def _seen(self, device_id: str) -> None:
        with self.quick_pool.connection() as conn:
            conn.execute("UPDATE devices SET last_seen_at = now() WHERE device_id = %s", (device_id,))

    # 配对（第 2.2 节）

    async def do_pair(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        code, name, platform = body.get("code"), body.get("name"), body.get("platform")
        versions = (body.get("app_version"), body.get("os_version"))
        if not (_str(code) and _str(name) and 0 < len(name) <= 200
                and platform in ("ios", "macos") and all(_str(v) for v in versions)):
            raise Api(400, "bad_request", "code、name、platform（ios / macos）、app_version、os_version 缺了或格式不对")
        sign_pub, push_pub = _pub(body.get("sign_pub")), _pub(body.get("push_pub"))
        if sign_pub is None or (push_pub is None if platform == "ios" else body.get("push_pub") is not None):
            raise Api(400, "bad_request", "公钥格式不对：sign_pub、push_pub 是 base64 的 65 字节 P-256 公钥，Mac 版 push_pub 为 null")
        out = await asyncio.to_thread(self._pair, caller, code, name, platform, sign_pub, push_pub, *versions)
        await reply.answer(201, out)

    def _pair(self, caller: Caller, code: str, name: str, platform: str, sign_pub: bytes, push_pub: bytes | None,
              app_version: str, os_version: str) -> dict:
        h = ingest.sha256_hex(code.strip().encode())
        with self.pool.connection() as conn:
            with conn.transaction():
                if conn.execute("SELECT 1 FROM pair_codes WHERE code_sha256 = %s AND used_at IS NULL AND expires_at > now()"
                                " AND 'chat' = ANY(scopes) FOR UPDATE", (h,)).fetchone():
                    try:
                        wire.verify(sign_pub, caller.base, caller.sig)
                    except InvalidSignature:
                        raise Api(400, "bad_request", "外层签名和请求里的 sign_pub 对不上") from None
                    device_id = "dev_" + secrets.token_hex(8)
                    conn.execute("UPDATE pair_codes SET used_at = now() WHERE code_sha256 = %s", (h,))
                    conn.execute("INSERT INTO devices (device_id, name, platform, sign_pub, push_pub, push_k, last_seen_at,"
                                 " app_version, os_version) VALUES (%s, %s, %s, %s, %s, %s, now(), %s, %s)",
                                 (device_id, name, platform, sign_pub, push_pub, self.keys.push[0].id,
                                  app_version, os_version))
                    log.info("配对了一台新设备：%s（%s）", device_id, platform)
                    return {"device_id": device_id, "server_time_ms": ledger.now_ms(), "protocol": 1}
            with self.code_lock:
                self.wrong_codes += 1
                burn = self.wrong_codes >= WRONG_CODES
                if burn:
                    self.wrong_codes = 0
            if burn:
                conn.execute("UPDATE pair_codes SET expires_at = now() WHERE used_at IS NULL AND expires_at > now()"
                             " AND 'chat' = ANY(scopes)")
                log.warning("配对码错了 %d 次：作废了所有没用的码", WRONG_CODES)
        raise Api(403, "bad_code", "配对码不对、过期、用过或已作废：在 Mac 上重新生成二维码再扫")

    # hello、推送令牌（第 3.4 节）

    async def do_hello(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        app_version, os_version = body.get("app_version"), body.get("os_version")
        if not (_str(app_version) and _str(os_version)):
            raise Api(400, "bad_request", "app_version、os_version 要字符串")
        k = self.keys.push[0].id

        def save() -> None:
            with self.pool.connection() as conn:
                conn.execute("UPDATE devices SET app_version = %s, os_version = %s, push_k = %s WHERE device_id = %s",
                             (app_version, os_version, k, caller.keyid))
        await asyncio.to_thread(save)
        if self.ctx.embedder is not None and not self.warming:   # App 一打开就 hello：先把向量模型热起来，不等它
            self.warming = True
            self.spawn(self.warm())
        await reply.answer(200, {"device_id": caller.keyid, "protocols": [1], "server_version": __version__,
                                 "server_time_ms": ledger.now_ms(), "ohttp_keys": wire.b64(self.keys.ohttp_keys()),
                                 "push_keys": self.keys.push_keys(), "cloud": self.cloud is not None})

    async def do_push_token(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        token, env = body.get("token"), body.get("env")
        if not (isinstance(token, str) and re.fullmatch(r"[0-9a-fA-F]{16,400}", token) and env in ("sandbox", "production")):
            raise Api(400, "bad_request", "token 是十六进制，env 是 sandbox 或 production")
        if caller.platform != "ios":
            raise Api(403, "forbidden", "只有 iPhone 登记推送令牌")

        def save() -> None:
            with self.pool.connection() as conn, conn.transaction():
                have = conn.execute("SELECT token, env FROM push_tokens WHERE device_id = %s AND invalid_at IS NULL"
                                    " FOR UPDATE", (caller.keyid,)).fetchone()
                if have and (have["token"], have["env"]) == (token.lower(), env):
                    return
                conn.execute("UPDATE push_tokens SET invalid_at = now(), reason = 'replaced' WHERE invalid_at IS NULL"
                             " AND (device_id = %s OR (token = %s AND env = %s))", (caller.keyid, token.lower(), env))
                conn.execute("INSERT INTO push_tokens (device_id, token, env) VALUES (%s, %s, %s)",
                             (caller.keyid, token.lower(), env))
        await asyncio.to_thread(save)
        await reply.answer(200, {})

    # 同步（第 3.2 节）

    async def do_sync(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        after, limit, wait = body.get("after"), body.get("limit", 200), body.get("wait", 0)
        if not (isinstance(after, str) and re.fullmatch(r"0|[1-9][0-9]{0,17}", after)
                and _int(limit, 1, 1000) and _int(wait, 0, 50)):
            raise Api(400, "bad_request", 'after 是上次回答的 cursor（十进制字符串，第一次写 "0"）；limit 1–1000；wait 0–50')
        self.synced[caller.keyid] = int(after)
        async with self.listening(caller, receive, poll=True) as lis:
            deadline = time.monotonic() + wait
            while True:
                lis.wake.clear()
                page = await asyncio.to_thread(self._sync, int(after), limit)
                left = deadline - time.monotonic()
                if page["items"] or left <= 0:
                    break
                try:
                    await asyncio.wait_for(lis.wake.wait(), left)
                except TimeoutError:
                    pass
                if lis.gone:
                    return
                if lis.revoked:
                    await reply.cut()
                    return
        await reply.answer(200, page)

    def _sync(self, after: int, limit: int) -> dict:
        with self.pool.connection() as conn:
            if after > ledger.max_seq(conn):
                raise Api(409, "cursor_reset", '游标比服务器最新的还大（库换过）：清掉本地缓存，从 "0" 重来')
            return {**ledger.sync_page(conn, after, limit, self._ban_states(conn)), "freshness": self._freshness(conn)}

    @staticmethod
    def _freshness(conn, *more: str) -> dict:
        return {src: v and {k: ledger.iso(t) for k, t in v.items()}
                for src, v in query.freshness(conn, [SOURCE, GW_SOURCE, *more]).items()}

    # 发消息、接着收、停止、看一轮（第 3.3 节）

    async def do_messages(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        conv, mid, text, tz, written = (body.get(k) for k in ("conversation_id", "message_id", "text", "tz", "written_ms"))
        if not (isinstance(conv, str) and re.fullmatch(UUID, conv) and isinstance(mid, str) and re.fullmatch(UUID, mid)
                and _str(text) and (tz is None or _str(tz))):
            raise Api(400, "bad_request", "conversation_id、message_id 是小写 UUID，text 是字符串，tz 不写或是时区名")
        if not (written is None or isinstance(written, int) and not isinstance(written, bool) and written >= 0):
            raise Api(400, "bad_request", "written_ms 不写，或者是按下发送那一刻的毫秒数（整数）")
        if not text.strip():
            raise Api(400, "bad_request", "消息是空的")
        if len(text) > MAX_TEXT:
            raise Api(413, "too_long", f"消息 {len(text)} 字，超过 {MAX_TEXT} 字")
        try:
            tz = tz and str(when.zone(tz))
        except ValueError as e:
            raise Api(400, "bad_request", f"{e}（写 IANA 的时区名，如 Europe/London）") from None
        # 这个请求半路取消也做完：消息写进了总账，这一轮就要跑起来
        scope = body.get("scope")
        if scope is not None:
            try:
                inputs.read(text, scope)
            except ValueError:
                raise Api(400, "bad_request", "消息范围、操作列表或资料区间无效") from None
        task = asyncio.ensure_future(self._take(caller.keyid, conv, mid, text, tz or when.local_zone(), written, scope))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())      # 没人等它了也算看过：不让 asyncio 把出错的内容打进日志
        await self.stream(caller, reply, (conv, await asyncio.shield(task)), -1, receive)

    async def _take(self, device_id: str, conv: str, mid: str, text: str, tz: str, written: int | None, scope=None) -> int:
        """收下一句，把这一轮跑起来，返回第几轮。同一个对话一次只收一句。同一个 message_id 重发：在跑的、有结果的就是那一轮；
        写下了却没跑起来的（写完以后、起线程以前出过错），现在跑起来，不再写一遍。
        名额（MAX_RUNNING）在等数据库以前占住：几个对话一起来，也只有这么多轮在跑；没跑起来就还回去。"""
        async with self.locks[conv]:
            old = await asyncio.to_thread(self._head, MESSAGE, mid)
            if old and ((conv, turn := self._same(old, conv, text, scope)) in self.runs or await asyncio.to_thread(self._ended, conv, turn, mid)):
                return turn
            if conv in self.running:
                raise Api(409, "turn_running", "这个对话正在回答", turn=self.running[conv].turn)
            if len(self.running) + self.taking >= MAX_RUNNING:
                raise Api(429, "busy", f"已经有 {MAX_RUNNING} 轮在跑，等一轮答完再发")
            self.taking += 1
            try:
                gw = gateway.Gateway(self.pool, self.ctx, self.cloud, self.s, device_id, assistant=self.assistant)
                run = await asyncio.to_thread(self._again, old) if old else await asyncio.to_thread(
                    self._accept, device_id, conv, mid, text, tz, written, scope)
                if isinstance(run, int):                 # 查过以后、写以前，同一句已经写进去了
                    return run
                threading.Thread(target=self.work, args=(run, gw), name=f"turn {conv}/{run.turn}", daemon=True).start()
                self.runs[(conv, run.turn)] = self.running[conv] = run     # 线程发来的事件排在后面，那时已经登记好了
                return run.turn
            except gateway.NotConfigured as e:
                raise Api(503, "unavailable", str(e)) from None
            finally:
                self.taking -= 1

    def _head(self, kind: str, ext_id: str) -> dict | None:
        with self.pool.connection() as conn:
            return ledger.head(conn, kind, ext_id)

    @staticmethod
    def _same(old: dict, conv: str, text: str, scope=None) -> int:
        """这个 message_id 用过（old：那条 chat.message）：是同一个对话里同样的一句，返回它是第几轮；不是：409。"""
        p = old["payload"]
        if (p["conversation_id"], p["text"], p.get("scope")) != (conv, text, scope):
            raise Api(409, "id_conflict", "这个 message_id 用过，内容不同")
        return p["turn"]

    def _ended(self, conv: str, turn: int, mid: str) -> bool:
        """不在跑的这一轮有没有结果。没有结果、又不能再跑一遍的，补写成中断，也算有结果：跑过一半的（已经发到云端，或者已经照这句话
        记过别的）会再发一次、把提醒再建一条；这个对话后面又问过别的了，回答会排到后面那一轮的前头。"""
        with self.pool.connection() as conn:
            later = conn.execute("SELECT 1 FROM chat_turns WHERE conversation_id = %s AND turn > %s LIMIT 1", (conv, turn)).fetchone()
            if later is None and ledger.turn_head(conn, conv, turn) is None and all(
                    ledger.head(conn, k, f"{conv}/{turn}") is None for k in (AUDIT_ASKED, AUDIT_REMEMBER, AUDIT_CORRECT)):
                return False
        if self._interrupt(conv, turn, mid):         # 现在才有的结果：和别的结果一样告诉他（再发这一句的那台设备正连着，多半自己取到）
            self.unanswered(conv, turn)
            self.loop.call_soon_threadsafe(lambda: self.spawn(self._tell(conv, turn, wait=True)))
        return True

    def _again(self, old: dict) -> Run:
        """写下了、没跑起来的那一句：照总账里的原样再跑。"""
        p = old["payload"]
        return Run(p["conversation_id"], p["turn"], old["device_id"], old["ext_id"], p["text"],
                   {"type": "accepted", "turn": p["turn"], "message": ledger.message_obj(old)}, p["tz"], ledger.ms(old["t_event"]), p.get("scope"))

    def _accept(self, device_id: str, conv: str, mid: str, text: str, tz: str, written: int | None, scope=None) -> Run | int:
        """定轮次，写下你的消息（新对话先写 chat.conversation），交给秘书网关之前。tz：消息的时区（App 带的，没带是这台 Mac 的）。
        written：你按下发送的时刻（App 带的）。断网时攒着、过后才到的（ledger.late）：这句话算那时说的，“明天”从那天算起；
        差得不多、比现在还晚（手机的钟快了）、没带的：算收到的时刻。
        对话各有各的锁，同一个编号可以从两个对话同时来：拿着收件的锁再查一遍，已经写过了就返回它是第几轮（内容不同：409）。"""
        self.catch_up()
        t = ledger.now_ms()
        if written is not None and ledger.late(written, t):
            t = written
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))     # 查“删了没有”到写进去之间删不进来
            authority.device(conn, device_id)
            if self._gone(conn, conv, mid):            # 对话删了；或者只删了后面几轮，又用被删的那句的编号重发
                raise Api(410, "erased", "这个对话（或这一句）已经彻底删了（local-helper erase）：在 App 里删掉本机那一份")
            if old := ledger.head(conn, MESSAGE, mid):
                return self._same(old, conv, text, scope)
            new = not conn.execute("SELECT 1 FROM chat_conversations WHERE conversation_id = %s", (conv,)).fetchone()
            last = conn.execute("SELECT coalesce(max(turn), 0) AS m FROM chat_turns WHERE conversation_id = %s",
                                (conv,)).fetchone()["m"]
            turn = max(last, gateway.next_turn(conn, conv) - 1) + 1
            recs = [ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": text.strip()[:20]}, t)] if new else []
            recs.append(ledger.record(MESSAGE, mid, {"conversation_id": conv, "message_id": mid, "text": text,
                                                     "turn": turn, "tz": tz, **({"scope": scope} if scope is not None else {})}, t))
            rows = {r["kind"]: r for r in (ledger.by_seq(conn, s) for s in ledger.append(
                conn, self.ctx.blobs, device_id, recs, self.s.max_batch_bytes))}
            if scope and scope.get("suspend"):
                consent.pause(conn, self.ctx.blobs, self.s.max_batch_bytes,
                              {"by": "talk", "conversation_id": conv, "turn": turn, "signed": True},
                              topics=scope["suspend"])
        self.catch_up()
        accepted = {"type": "accepted", "turn": turn, "message": ledger.message_obj(rows[MESSAGE])}
        if new:
            accepted["conversation"] = ledger.conversation_obj(rows[CONVERSATION])
        return Run(conv, turn, device_id, mid, text, accepted, tz, t, scope)

    @property
    def assistant(self) -> runtime.Assistant | None:
        return self._assistant or runtime.local(self.ctx.vision)

    def _authorize_dispatch(self, run, since, snap):
        try:
            with self.pool.connection() as conn:
                kernel.authorize(self, conn, run, since, snap and snap.mail_reads)
        except Conflict as denied:
            if denied.result.code == "erased":
                raise gateway.Erased(run.message_id) from None
            raise gateway.AccessDenied(denied.result.code) from None

    def private_memory(self, line, run, snap=None):
        assistant = self.assistant
        if run is not None:
            assistant = replace(assistant, guard=lambda: self._authorize_dispatch(run, snap.since, snap))
        return memory.hushed(lambda: sensitive.assess(assistant, line, run and run.abort).private)

    def commit_actions(self, turn, snap, plan, trace, stamp, *, chain=None):
        """Only this signed chat adapter may use its local privacy assessor before a write."""
        from .tools import line

        private = {}
        for action in plan.actions:
            if isinstance(action, Remember) and action.line not in private:
                turn.message.require(action.tool, action.replaces, kind=action.kind)
                line(action.line)
                private[action.line] = bool(action.watch) or self.private_memory(action.line, turn, snap)
        return kernel.execute(self, turn, snap, plan, trace, stamp, chain=chain, private=private)

    def actions(self, turn: Run, assistant: runtime.Assistant, *, materials=None, found=(), since=None,
                chain=None, completed=()):
        """Only this host binds a signed message and snapshot to the execution capability."""
        policy = assistant.policy
        history = min(policy.history, HISTORY)
        options = dict(mode=policy.context_mode, initial_chars=policy.initial_chars)
        chain = chain or batches.Chain()
        delivered = chain.snapshot
        stamp = dict(model=assistant.name, prompt=f"actions-{policy.version}")
        trace = []

        def prepare(previous):
            view = kernel.snapshot(self, turn, history, policy.memory, previous=previous, **options)
            if previous:
                # Already dispatched in this signed turn. Current rows still
                # require a matching version in the write transaction.
                view.versions = previous.versions | view.versions
                view.pages = dict(previous.pages)
                view.mail_reads = {k: v.copy() for k, v in previous.mail_reads.items()}
            if completed:
                view.context["completed"] = completed
            if materials is not None:
                with self.pool.connection() as conn:
                    if erase.wiped(conn, since):
                        raise gateway.Erased(turn.message_id)
                    view.sources |= consent.drawn(conn, found, since)
                view.since = since
                view.context["materials"] = materials
            return view

        snap = prepare(delivered)

        def admit():
            nonlocal delivered
            with self.pool.connection() as conn:
                kernel.authorize(self, conn, turn, snap.since, snap.mail_reads)
            delivered = snap

        def refresh(failure):
            nonlocal snap
            snap = prepare(delivered)
            key = failure.evidence["target"]
            current = next((r["version"] for k in ("reminders", "memory") for r in snap.context[k] if r["id"] == key), None)
            return snap.context, {"target": key, "version": current}

        proposed, selection = None, set()

        def commit(plan: Plan):
            nonlocal proposed, selection
            proposed = plan
            if disabled := sorted({a.tool for a in plan.actions} - set(policy.tools)):
                raise Conflict("tool_unavailable", tools=disabled)
            selection = snap.selection(plan.answer_ids if isinstance(plan, Choice) else None, policy.context_mode)
            return self.commit_actions(turn, snap, plan, trace, stamp, chain=chain)

        result = assistant.run("actions", snap.context, Plan, commit, trace, turn.abort, refresh=refresh, before_dispatch=admit,
                               query=lambda req: kernel.query(self, turn, snap, req))
        if result.code == "erased":
            raise gateway.Erased(turn.message_id)
        if result.code not in ("ok", "replayed"):
            # Failed preflight records neither observations nor versions from the rejected input.
            snap = delivered or kernel.Snapshot(snap.since, {}, set(), {"source": turn.message_id}, set())
            result = kernel.execute(self, turn, snap, Plan(actions=[], question=None), trace, stamp, chain=chain, failure=result,
                                    rejected=proposed if result.code != "invalid_schema" else None)
            if result.code != "replayed":
                return result.evidence, snap.sources, set()
        sources = snap.sources
        if result.code == "replayed":
            sources = sources | consent.unpack(result.evidence.pop("seen", None))
        if selection is not None:
            selection.update(e["id"] for e in result.evidence.get("effects", ()))
        return result.evidence, sources, selection

    def work(self, run: Run, gw: gateway.Gateway) -> None:
        """后台线程：跑秘书网关，事件交回事件循环。点了停止：abort 断开正在等的请求，网关记一版 failed / cancelled。
        本机规划器只读已认证的消息和本地快照。执行结果作为备注交给回答流程。"""
        def post(ev: dict) -> None:
            self.loop.call_soon_threadsafe(self.event, run, ev)

        chain = batches.Chain()

        def note(**references) -> gateway.Noted:
            step, sources, selection = self.actions(run, gw.assistant, chain=chain, **references)
            outcome = chain.outcome or step
            question = outcome.get("question")
            receipt = memory.ban_notice(outcome.get("error"), outcome.get("effects", [])) or receipts.heading(outcome)
            lines = outcome.get("lines", ())
            return gateway.Noted(text="\n".join(lines) or None, sources=sources,
                                 ask={"said": question, "agent": True} if question else None, receipt=receipt,
                                 external=receipts.external(outcome),
                                 itemized=len(lines) if outcome.get("itemized") else 0,
                                 targets=[x.get("id") for x in outcome.get("items", ())],
                                 selection=selection, code=step.get("error") or "ok",
                                 effects=step.get("effects", []), batch=chain.count, batch_size=len(step.get("items", ())))

        def guard():
            self._authorize_dispatch(run, since, chain.snapshot)

        deadline = threading.Timer(min(gw.assistant.policy.turn_timeout, 1800), run.abort.fire)
        deadline.daemon = True
        deadline.start()
        try:
            self.sync_memory()
            with self.pool.connection() as conn:
                since = erase.ledger_top(conn)
            gw.assistant = replace(gw.assistant, guard=guard)
            self.loop.call_soon_threadsafe(self.unfilled.set)
            for ev in gw.ask(run.conversation, run.turn, run.text, tz=run.tz, at=_at(run.t_ms), abort=run.abort,
                             message=run.message, note=note, gone=lambda conn: self._gone(conn, run.conversation, run.message_id)):
                if ev["type"] == "done":
                    post(self._done(run, ev))
                elif ev["type"] == "stage":
                    post({"type": "stage", "stage": ev["stage"], "t_ms": ev["t_ms"]})
                elif ev["type"] == "delta":
                    post({"type": "delta", "text": ev["text"]})
        except Cancelled:
            self.unanswered(run.conversation, run.turn)
            post({"type": "error", "error": "cancelled", "detail": self._failure_detail(run.conversation, run.turn, "cancelled")})
            return
        except gateway.Erased:   # 回答到一半，有东西被彻底删了，停下：是这个对话、这一句、这一轮，还是这一轮用到的资料，拿着锁看
            code = MATERIAL
            try:
                code = self._erased_midway(run)
                log.info("对话 %s 第 %d 轮：回答到一半，%s，停下", run.conversation, run.turn, ERASED[code])
                self.unanswered(run.conversation, run.turn)
            finally:                                  # 记不进去：不知道这一轮还在不在，不说它删了（App 会把他那句删掉）
                post({"type": "error", "error": code, "detail": ERASED[code]})
            return
        except Exception as e:  # noqa: BLE001 —— 把原因交给 App。网关里出的错它已经记成 failed；还没交给它就出错的，在这里记
            log.error("秘书网关：对话 %s 第 %d 轮出错：%s，%s", run.conversation, run.turn, gateway.error_code(e), where(e))
            if isinstance(e, ModelUnavailable):
                self.model_failed(e)
            try:
                self._interrupt(run.conversation, run.turn, run.message_id, gateway.error_text(e), gateway.error_code(e))
                self.unanswered(run.conversation, run.turn)
            finally:                                  # 记不进去（数据库断了，入口会重启、补写中断）：这一轮也要有结尾
                post({"type": "error", "error": gateway.error_code(e),
                      "detail": self._failure_detail(run.conversation, run.turn, gateway.error_text(e))})
            if isinstance(e, Rejected):               # 是这一句的事，还是换了参数什么都不收：问一句最短的
                try:
                    self.assistant.ping()
                except ModelUnavailable as down:
                    self.model_failed(down)
            return
        finally:
            deadline.cancel()
        self.model_ok()
        if not self.after(run.conversation, run.turn, run.text, run.tz, run.t_ms, run.message_id):
            left = {"conv": run.conversation, "turn": run.turn, "status": "done", "text": run.text, "tz": run.tz, "t_ms": run.t_ms,
                    "message_id": run.message_id, "did": ["cloud", "names"]}
            self.loop.call_soon_threadsafe(lambda: self.spawn(self.leftovers([left])))

    def after(self, conv: str, turn: int, text: str, tz: str, t_ms: int, message_id: str, did: tuple[str, ...] = ()) -> bool:
        """一轮答完以后的几步（did：以前做过了的不做）。返回做完没有：找跟进时本地模型连不上，没有做完。"""
        ok = True
        for name, label, part in (
                ("cloud", "问你发不发云端", lambda: consent.after(self, conv, turn)),
                ("names", "问一个名字是不是隐私", lambda: names.ask(self, conv, turn)),
                ("inferred", "找以后该跟进的事", lambda: followups.infer(self, conv, turn, text, tz, t_ms, message_id))):
            if name in did:
                continue
            try:
                gateway.afresh(part)
            except gateway.Erased:
                log.info("对话 %s 第 %d 轮：%s时对话被彻底删了，不记", conv, turn, label)
            except Exception as e:  # noqa: BLE001 —— 后台活：出错告诉用户
                self.job_error(name, label, e)
                ok = ok and not isinstance(e, ModelUnavailable)
        return ok

    def unfinished(self) -> list[dict]:
        """启动时（还没有新的一轮）：上次停下时没做完收尾的几轮，最近 LEFT_DAYS 天的。答完了、没有找跟进的留底（最后一步，做完才写）：
        后台那几步要补做，did 是做过了的（写了发不发云端的决定、问过名字）。没答完的（答到一半断了，或者记成没答完、还没告诉他就断了）：
        把已经做了的告诉他（unanswered，说过的不再说）。"""
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT t.conversation_id AS conv, t.turn, h.status, q.payload->>'text' AS text, q.payload->>'tz' AS tz,"
                " (extract(epoch FROM q.t_event) * 1000)::bigint AS t_ms, q.ext_id AS message_id FROM chat_turns t JOIN records q ON q.source_id = %(app)s AND q.kind = %(said)s"
                "  AND q.ext_id = t.message_id AND q.erased_by IS NULL"
                " CROSS JOIN LATERAL (SELECT payload->>'status' AS status FROM records"
                "  WHERE source_id = %(gw)s AND kind = %(turn)s AND ext_id = t.conversation_id || '/' || t.turn AND erased_by IS NULL"
                "  ORDER BY t_captured DESC, seq DESC LIMIT 1) h"
                " WHERE q.t_event > now() - make_interval(days => %(days)s) AND (h.status = 'done'"
                "  AND EXISTS (SELECT 1 FROM devices d WHERE d.device_id=q.device_id AND d.sign_pub IS NOT NULL AND d.revoked_at IS NULL)"
                "  AND NOT EXISTS (SELECT 1 FROM records a"
                "   WHERE a.source_id = %(app)s AND a.kind = %(inferred)s AND a.ext_id = t.conversation_id || '/' || t.turn)"
                "  OR h.status = 'failed') ORDER BY q.t_event",
                {"app": SOURCE, "gw": GW_SOURCE, "said": MESSAGE, "turn": TURN, "inferred": AUDIT_INFERRED, "days": LEFT_DAYS}).fetchall()
            for r in rows:
                r["did"] = [d["step"] for d in conn.execute(
                    "SELECT DISTINCT CASE WHEN kind = %s THEN 'cloud' ELSE 'names' END AS step FROM records WHERE source_id = %s"
                    " AND payload->>'conversation_id' = %s AND (payload->>'turn')::int = %s AND (kind = %s AND payload->>'point' = %s"
                    " AND payload->'refs' @> '[{\"kind\": \"gateway.turn\"}]' OR kind = %s AND payload->>'point' = %s)",
                    (DECISION, SOURCE, r["conv"], r["turn"], DECISION, decisions.CLOUD, LEARN, decisions.NAME))]
        return rows

    async def leftovers(self, rows: list[dict]) -> None:
        """答完了的几轮，补做没做完的收尾，一轮一轮来：上次停下时剩的（unfinished），刚答完、找跟进时本地模型连不上的。
        还是连不上（开机头几分钟常这样）：过一会儿再补。"""
        for r in rows:
            while not await asyncio.to_thread(self.after, r["conv"], r["turn"], r["text"], r["tz"], r["t_ms"],
                                              r["message_id"], tuple(r["did"])):
                r["did"] = ["cloud", "names"]
                await asyncio.sleep(LEFT_WAIT)

    def unanswered(self, conv: str, turn: int) -> None:
        """这一轮没答完（出错、点了停止、入口重启断了）：建了的提醒、做了的改动，和还没办的，在这个对话里
        说一句（told.made），不然他只看到“没答出来”，会再说一遍（again.py）。等完才算这一轮结束：他马上重发，看得到上一轮做了什么。
        这一轮没答完会另外告诉他（_tell，写的是这一条的摘要）的，这一句自己不弹；他点了停止的那一轮没有别的会弹，照常。"""

        def tell() -> None:
            with self.pool.connection() as conn:
                since = erase.ledger_top(conn)
                said = told.made(conn, conv, turn, since)
                itself = told.result(conn, conv, turn) is not None
            if said:
                text, line, seen = said
                self.say(conv, "made", text, line, since=since, seen=seen, extra={"turn": turn}, push=False, quiet=itself)
        try:
            gateway.afresh(tell)
        except gateway.Erased:
            log.info("对话 %s 第 %d 轮：没答完，对话又被彻底删了，不说", conv, turn)
        except Exception as e:  # noqa: BLE001 —— 后台活：出错告诉用户，这一轮照样结束
            self.job_error("made", "说没答完的那一轮做了什么", e)

    def _done(self, run: Run, ev: dict) -> dict:
        """答完的这一轮，照总账里现在的那一版：写进去以后、读回来以前，它用到的东西彻底删了的，是擦过的那一版（erase._scrub）。
        这一轮删了：gateway.Erased。"""
        with self.pool.connection() as conn:
            row = ledger.answered(conn, run.conversation, run.turn)
        return {"type": "done", "turn": ledger.turn_obj(row, run.message_id), "message": ledger.answer_obj(row),
                "outgoing": row["payload"].get("outgoing"), "took_ms": ev["took_ms"]}

    def _erased_midway(self, run: Run) -> str:
        """回答到一半，有东西被彻底删了（gateway.Erased）：这一轮怎么算完，返回 ERASED 里的一样。这个对话、他这一句、这一轮删了的：什么都不写。
        都还在，删的是它用到的资料：补写一版没答完，不然别的设备上它一直在答。照锁里读到的那一版写（删除已经擦过），不照手里的。"""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            if self._gone(conn, run.conversation, run.message_id, run.turn):
                return "erased"
            self._cut_short(conn, run.conversation, run.turn, run.message_id, ERASED[MATERIAL], MATERIAL)
        self.catch_up()
        return MATERIAL

    def event(self, run: Run, ev: dict) -> None:
        """事件循环里：收下网关的一个事件。结尾的事件：这一轮不算在跑了，10 分钟后从内存里删（有东西彻底删了的：马上删）；
        答完了、没答完都告诉他（他点了停止的、删了的不说）；发起的设备还连着：先等它说收到了（_tell）。"""
        run.add(ev)
        if ev["type"] not in END:
            return
        run.end = ev
        run.ended.set()
        if self.running.get(run.conversation) is run:
            del self.running[run.conversation]
        if ev.get("error") in ERASED:              # 彻底删了：内存里的事件马上扔掉（里面有回答的原文，可能照着删掉的资料说的）
            self.runs.pop((run.conversation, run.turn), None)
        else:
            self.loop.call_later(KEEP, self.runs.pop, (run.conversation, run.turn), None)
        if ev.get("error") in ("cancelled", "erased"):
            return
        self.spawn(self._tell(run.conversation, run.turn, wait=any(lis.device_id == run.device_id and not lis.gone for lis in run.listeners)))

    async def _tell(self, conv: str, turn: int, wait: bool) -> None:
        """这一轮有了结果，告诉他一次：问的（点了发的）那台设备取到了就是知道了，不然推给 iPhone；推到了一台（没有手机可推的不推）、它取到了，
        记一笔（told.py）。在那以前入口停了，下次启动接着说，已经推到了的那几台不再推。一台都没推到（Apple 拒了，一天都连不上）：不算告诉过，
        不记，等那台设备自己来取。
        wait：那台设备像是还连着，或者入口刚起来、它正要接着来。不一定：手机没信号、换了网，连接断了这边看不出来。App 连着就一直在同步，
        取到这一轮的结果会带着更大的游标再来（do_sync）：等它一会儿，还没来就是没收到，推。
        这一会儿里他又点了发、又有了结果：说那一个，这一个不说了。"""
        if (r := await asyncio.to_thread(self._result, conv, turn)) is None:
            return

        def heard() -> bool:
            return self.synced.get(r.device_id, 0) >= r.seq

        def still() -> bool:               # 等着再推的这一阵里，他自己取到了，或者又点了发、说的已经是另一个结果：不推了
            now = self._result(conv, turn)
            return not heard() and now is not None and now.at_ms == r.at_ms

        async def until(over: Callable[[], bool]) -> None:
            while not heard() and not over():
                await asyncio.sleep(0.2)
        end = self.loop.time() + (HEARD if wait else 0)
        await until(lambda: self.loop.time() >= end)
        if not heard():
            now = await asyncio.to_thread(self._result, conv, turn)
            if now is None or now.at_ms != r.at_ms:
                return
            sent = await self.pusher.send("answer", conv, f"{conv}/{turn}", "秘书", now.line if now.answer is None else now.answer,
                                          got=now.got, fixed=now.answer is None, still=still)
            await until(lambda: all(t.done() for t in sent))
            if sent and not now.got and not any(t.done() and not t.cancelled() and not t.exception() and t.result() for t in sent):
                await until(lambda: False)
        with suppress(gateway.Erased):
            await asyncio.to_thread(self.write, [told.mark(conv, turn, r.at_ms, heard())], since=None, conv=conv)

    def _result(self, conv: str, turn: int) -> told.Result | None:
        with self.pool.connection() as conn:
            return told.result(conn, conv, turn)

    async def stream(self, caller: Caller, reply: Reply, key: tuple[str, int], after: int, receive) -> None:
        """流式回答：先回放 after 之后的，这一轮还在跑就接着推新的。不在内存里了：只回 accepted 和结尾。"""
        async with self.locks[key[0]]:                 # 刚写下、正要跑起来的那一句：等它登记好
            run = self.runs.get(key)
        if run is None or run.closed:
            evs = await asyncio.to_thread(self._replay, *key)
            # A source may have been erased without deleting this turn. Never
            # replay old deltas or failure details over the scrubbed ledger.
            if run is None or any(run.end.get(k) != evs[-1].get(k) for k in ("type", "detail", "message", "outgoing")):
                self.runs.pop(key, None)
                reply.status = 200
                await reply.write([wire.line({"status": 200}), *map(wire.line, evs)], final=True)
                return
        async with self.listening(caller, receive) as lis:
            run.listeners.add(lis)
            try:
                sent, first = after, True
                while not reply.finished:
                    lis.wake.clear()
                    new = self._new(run, sent)
                    if first:                                # 第 0 块：状态行和已有的事件，马上发
                        reply.status, first = 200, False
                        await reply.write([wire.line({"status": 200}), *map(wire.line, new)],
                                          final=bool(new) and new[-1]["type"] in END)
                    elif lis.gone:
                        return
                    elif lis.revoked:
                        await reply.cut()
                        return
                    elif new:
                        await reply.pace()
                        new = self._new(run, sent)
                        await reply.write([*map(wire.line, new)], final=new[-1]["type"] in END)
                    elif time.monotonic() - reply.last >= PING:
                        await reply.write([wire.line({"type": "ping"})])
                    else:
                        try:
                            await asyncio.wait_for(lis.wake.wait(), PING - (time.monotonic() - reply.last))
                        except TimeoutError:
                            pass
                        continue
                    if new:
                        sent = new[-1]["n"]
            finally:
                run.listeners.discard(lis)

    @staticmethod
    def _new(run: Run, sent: int) -> list[dict]:
        """after（sent）之后的事件。这一轮已结束：结尾的 done 或 error 就算收过（after 不小于它的 n）也再给一次，流总以它结束。"""
        new = [e for e in run.events if e["n"] > sent]
        if run.closed and (not new or new[-1] is not run.events[-1]):
            new.append(run.events[-1])
        return new

    def _failure_detail(self, conv, turn, fallback):
        try:
            with self.pool.connection() as conn:
                return told.detail(conn, conv, turn) or fallback
        except Exception:  # The ledger may still be unreachable. Never submit another action here.
            return "这轮回答中断，操作结果未知。请先核对记录。"

    def _replay(self, conv: str, turn: int) -> list[dict]:
        """这一轮不在内存里了：从总账拼出 accepted（n=0）和结尾的 done 或 error（n=1）。"""
        with self.pool.connection() as conn:
            q, h = ledger.question(conn, conv, turn), ledger.turn_head(conn, conv, turn)
        if q is None:
            raise Api(404, "not_found", "没有这一轮")
        out = [{"n": 0, "type": "accepted", "turn": turn, "message": ledger.message_obj(q)}]
        if h is None or h["payload"]["status"] not in ("done", "failed"):
            return [*out, {"n": 1, "type": "error", "error": "interrupted", "detail": "这一轮没在跑，也没有结果：原样再发一次"}]
        p = h["payload"]
        if p["status"] == "done":
            out.append({"n": 1, "type": "done", "turn": ledger.turn_obj(h, q["ext_id"]), "message": ledger.answer_obj(h),
                        "outgoing": p.get("outgoing"), "took_ms": p["took_ms"]})
        else:
            code = p.get("error_code") or (p["error"] if p["error"] in ("cancelled", "interrupted") else "internal")
            out.append({"n": 1, "type": "error", "error": code,
                        "detail": self._failure_detail(conv, turn, p["error"])})
        return out

    async def do_events(self, caller: Caller, reply: Reply, body: dict, receive, conv: str, turn: str) -> None:
        after = body.get("after", -1)
        if not _int(after, -1, 1 << 31):
            raise Api(400, "bad_request", "after 是整数（-1 是从头）")
        await asyncio.to_thread(self._check, conv, int(turn))
        await self.stream(caller, reply, (conv, int(turn)), after, receive)

    async def do_cancel(self, caller: Caller, reply: Reply, body: dict, receive, conv: str, turn: str) -> None:
        """任何一台配好的设备都能停任何一轮。断开这一轮正在等的请求，等网关记好 failed（毫秒级）再回。"""
        await asyncio.to_thread(self._check, conv, int(turn))
        run = self.runs.get((conv, int(turn)))
        if run is not None and run.end is None:
            run.abort.fire()
            await run.ended.wait()
        await reply.answer(200, {"turn": (await asyncio.to_thread(self._turn, conv, int(turn)))["turn"]})

    async def do_turn(self, caller: Caller, reply: Reply, body: dict, receive, conv: str, turn: str) -> None:
        await asyncio.to_thread(self._check, conv, int(turn))
        await reply.answer(200, await asyncio.to_thread(self._turn, conv, int(turn)))

    def _turn(self, conv: str, turn: int) -> dict:
        with self.pool.connection() as conn:
            q, h = ledger.question(conn, conv, turn), ledger.turn_head(conn, conv, turn)
            if q is None:
                raise Api(404, "not_found", "没有这一轮")
            if h is None:
                raise Api(404, "not_found", "这一轮还没写进留底（还在查资料、换代号）")
            h, = ledger.safe_failures(conn, [h])
            record = dict(h["payload"])
            if not ledger.cloud_called(record):
                record["outgoing"] = None
            return {"turn": ledger.turn_obj(h, q["ext_id"]), "seq": h["seq"], "record": record, "explain": decisions.turn_lines(conn, conv, turn),
                    "freshness": self._freshness(conn)}

    # 通知上写什么（第 3.14 节）

    async def do_banner(self, caller: Caller, reply: Reply, body: dict, receive, message_id: str) -> None:
        if body:
            raise Api(400, "bad_request", "没有参数")
        conv, _, turn = message_id.partition("/")
        run = turn and self.runs.get((conv, int(turn)))
        if run and run.end is None and (r := await asyncio.to_thread(self._result, conv, int(turn))) and r.answer is None:
            await run.ended.wait()                       # 记成没答完了，认改动、筛提醒的还没停下：等它们，才知道做了什么
        await reply.answer(200, await asyncio.to_thread(self._banner, message_id))

    def _banner(self, message_id: str) -> dict:
        """秘书的一条消息（主动说的，或一轮的回答「对话/第几轮」），此刻弹出来的通知上写什么：Mac 版 App 弹以前问。标题、一句话和推送的一样，
        也过 kept.banner；没答完的一轮写推送的那一句（told.failed），写死的，不用过（他点了停止的不说）。它可能要问本机模型，几秒，那时候不拿着数据库连接：删没删放在它后面看，这几秒里删了的也不给。"""
        conv, _, turn = message_id.partition("/")
        fixed = None
        with self.pool.connection() as conn:
            if turn:
                h = ledger.turn_head(conn, conv, int(turn))
                p = h["payload"] if h else {"status": None}
                title, text = "秘书", p["answer"] if p["status"] == "done" else None
                if p["status"] == "failed" and p.get("error_code") != "cancelled":
                    fixed = told.failed(conn, conv, int(turn))
            else:
                h = ledger.head(conn, PROACTIVE, message_id)
                title, text = (banner_title(h["payload"]["reason"]), h["payload"]["summary"]) if h else (None, None)
        line = fixed if text is None else kept.banner(self.pool, self.assistant, message_id, text)
        with self.pool.connection() as conn:
            gone = self._gone(conn, conv, turn=int(turn)) if turn else Pusher.erased(conn, message_id)
            if gone:
                raise Api(410, "erased", "这一条已经彻底删了（local-helper erase）")
            if line is None:
                raise Api(404, "not_found", "没有这一条，或者这一轮还没答完、是他自己停的")
            return {"title": title, "body": line, "freshness": self._freshness(conn)}

    # 替你定的事（第 3.9 节）

    async def do_decisions(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        limit, before, mine = body.get("limit", 50), body.get("before"), body.get("mine", False)
        by = {k: body[k] for k in ("reminder_id", "message_id", "conversation_id", "errand_id", "memory_id", "point") if k in body}
        turn = body.get("turn")
        if not (set(body) <= {"limit", "before", "mine", "turn", *by}
                and _int(limit, 1, decisions.MAX) and (before is None or _int(before, 1, 1 << 62))
                and isinstance(mine, bool) and len(by) <= 1 and all(_str(v) and 0 < len(v) <= 64 for v in by.values())
                and by.get("point", decisions.NAME) == decisions.NAME
                and (turn is None or ("conversation_id" in by and _int(turn, 1, 999_999_999)))):
            raise Api(400, "bad_request", f"limit 1–{decisions.MAX}；before 是上一页最后一条的 seq；mine 是 true/false；"
                      "筛法最多一种：reminder_id、message_id、conversation_id（可以带 turn）、errand_id、memory_id、point（只有 name）")
        await reply.answer(200, await asyncio.to_thread(self._decisions, limit, before, mine, by, turn))

    def _decisions(self, limit: int, before: int | None, mine: bool, by: dict, turn: int | None) -> dict:
        with self.pool.connection() as conn:
            return {**decisions.listing(conn, limit=limit, before=before, mine=mine, turn=turn, **by),
                    "freshness": self._freshness(conn, ERRAND_SOURCE)}

    # 记住的事（第 3.10 节）：看、改一句、去掉、加一条；撤销“记下了”

    async def do_memory(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        if body:
            raise Api(400, "bad_request", "没有参数：在用的、以前的一次全给")
        out = await asyncio.to_thread(self._memory)
        self.unfilled.set()                           # 文件里刚改的、刚写的：补上里面的名字
        await reply.answer(200, out)

    def _ban_states(self, conn):
        return memory.BanStates(conn, self.now(), heartbeat.hours(self.s), heartbeat.DAILY)

    def _entry_obj(self, entry: dict) -> dict:
        with self.pool.connection() as conn:
            return memory.entry_obj(entry, self._ban_states(conn))

    def _memory(self) -> dict:
        entries = memory.listing(self.memory_files())
        with self.pool.connection() as conn:
            states = self._ban_states(conn)
            return {"memory": [memory.entry_obj(e, states) for e in entries], "freshness": self._freshness(conn)}

    async def do_memory_add(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        kind, line = body.get("kind"), _line(body.get("line"))
        if set(body) != {"kind", "line"} or kind not in ("fact", "habit") or line is None:
            raise Api(400, "bad_request", f'写成 {{"kind":"fact"或"habit","line":"一句"}}；{ONE_LINE}')
        await self._by_hand(reply, memory.add, memory.KIND[kind], line, {"by": "app", "device_id": caller.keyid})

    async def do_memory_change(self, caller: Caller, reply: Reply, body: dict, receive, mid: str) -> None:
        """seen：他在屏幕上看到的那一句（不是总账里那个 seen：那是这一条出自哪里，consent.Source）。"""
        by, seen = {"by": "app", "device_id": caller.keyid}, body.pop("seen", None)
        if _str(seen) and body == {"status": "removed"}:
            e = await self._memory_call(memory.undo, mid, {"by": "undo", "device_id": caller.keyid}, by, seen=seen)
            return await reply.answer(200, {"memory": await asyncio.to_thread(self._entry_obj, e[0])})
        line = _line(body.get("line"))
        if not _str(seen) or set(body) != {"line"} or (line is None and body["line"] is not None):
            raise Api(400, "bad_request", '三选一：{"line":"改过的一句"}（不在用的回到在用）、{"line":null}（不用了，等于在文件里删这一行）、'
                      f'{{"status":"removed"}}（撤销“记下了”：它换掉的那条回来），都带 "seen"：你看到的那一句；{ONE_LINE}')
        await self._by_hand(reply, memory.edit, mid, line, by, seen)

    async def _by_hand(self, reply: Reply, fn: Callable, *args) -> None:
        """在 App 里写了一条：回它现在的样子。"""
        entry = await self._memory_call(fn, *args)
        await reply.answer(200, {"memory": await asyncio.to_thread(self._entry_obj, entry)})

    async def _memory_call(self, fn: Callable, *args, **kw):
        try:
            return await asyncio.to_thread(fn, self.memory_files(), *args, **kw)
        except memory.Gone:
            raise Api(410, "erased", "这一条已经彻底删了（local-helper erase memory）") from None
        except memory.NotFound:
            raise Api(404, "not_found", "没有这一条") from None
        except memory.Duplicate:
            raise Api(409, "duplicate", "已经记着一样的一句了") from None
        except memory.PolicyChange:
            raise Api(409, "policy_change", "原禁令仍保留。请核对有效期，要更换正文请先明确撤销原禁令，再另行添加。") from None
        except memory.Changed as e:
            current = await asyncio.to_thread(self._entry_obj, e.entry)
            raise Api(409, "changed", "这一条在别处改过了，不是你看到的那一句：没有改", memory=current) from None
        finally:
            self.unfilled.set()                       # 都先读回了文件（没改成的也是）：补上里面的名字，习惯管着程序哪一样也是这时认的

    def memory_files(self) -> memory.Files:
        return memory.Files(self.pool, self.ctx.blobs, self.s.max_batch_bytes, Path(self.s.about_me), Path(self.s.habits),
                            lambda e: self.job_error("memory", "重写记忆的两个文件", e), lambda key, text: self.failed(key, text, since=None, seen=set()))

    def sync_memory(self) -> None:
        """读回记忆的两个文件、重写（memory.sync）。出错告诉用户（job_failed），不挡着别的活。"""
        try:
            memory.sync(self.memory_files())
        except Exception as e:  # noqa: BLE001 —— 读回出错：告诉用户，别的照常
            self.job_error("memory", "读回记忆的两个文件", e)

    def fill_memory(self) -> None:
        """记住的事里还没看过的、还没填 values 的，问本地模型（memory.fill；一次能问几分钟）。几次都没填上的告诉他是哪一条；出错告诉用户
        （连不上本地模型的交给心跳），没填的下次再填。看完以前，打开着的授权都不算数（consent.sendable）。"""
        try:
            for e, why in memory.fill(self.memory_files(), self.assistant):
                self.gave_up(e, why)
        except Exception as e:  # noqa: BLE001
            self.job_error("memory", "认记住的事里的名字", e)

    def gave_up(self, e: dict, why: str) -> None:
        """记住的一条，里面的名字填了几次都没填上、条件没看准（memory.fill 返回的）：告诉他是哪一条（why）。这一会儿他改了、去掉了、彻底删了：不说。
        说的时候引着那一句，彻底删了它的时候这条消息一起删（erase._gave_up）。"""
        def part() -> None:
            with self.pool.connection() as conn:
                since = erase.ledger_top(conn)
                still = any(x["id"] == e["id"] and x["line"] == e["line"] for x in memory.active(conn))
            if still:
                self.failed(f"memory:{e['id']}", why,
                            since=since, seen=consent.recalled([e], since))
        gateway.afresh(part)

    async def fills(self) -> None:
        """填 values 只有这一个后台任务，启动时看一遍，读回、改了记忆就叫醒它（unfilled）：一轮回答不等它，连着改几条也只占一个线程。
        填的时候又改了：填完再看一遍。"""
        while True:
            await asyncio.to_thread(self.fill_memory)
            await self.unfilled.wait()
            self.unfilled.clear()

    # 提醒（第 3.4 节）

    async def do_reminder(self, caller: Caller, reply: Reply, body: dict, receive, rid: str) -> None:
        reason = body.get("reason")
        if set(body) == {"status"} and body["status"] in ("done", "cancelled"):
            want = {"status": body["status"]}
        elif set(body) == {"status", "reason"} and body["status"] == "cancelled" and _str(reason) \
                and 0 < len(reason.strip()) <= MAX_REASON:
            want, reason = {"status": "cancelled"}, reason.strip()
        elif (set(body) == {"due_ms"} or set(body) == {"skip", "due_ms"} and body["skip"] == "next") and _int(body["due_ms"], 0, 1 << 47):
            want = body
        else:
            raise Api(400, "bad_request",
                      '四选一：{"status":"done"}、{"status":"cancelled"}（可以带 "reason"：取消的原因）、{"due_ms":毫秒}、'
                      '{"skip":"next","due_ms":毫秒}（重复的提醒跳过下一次；due_ms 是界面上看到的那一次）')
        await reply.answer(200, {"reminder": await asyncio.to_thread(self._patch, caller.keyid, rid, want, reason)})

    def _patch(self, device_id: str, rid: str, want: dict, reason: str | None = None) -> dict:
        """改提醒。同一个请求来两遍、两台设备各点一次，和点一次一样：改了也还是现在这个样子的，什么都不写，原样回。
          · 标完成：一次性的整条完成；重复的只标已经到点、还没标完成的那一次（记下 done_ms），没有这样的一次就不变。
          · 取消：整条取消。已经不在等的（取消了、完成了）不变。
          · 跳过下一次（{"skip":"next","due_ms":界面上看到的那一次}）：现在的下一次就是它才跳，记下跳过的是哪一次（skipped_ms），
            响过、还没标完成的那一次照旧等着标；不是它（跳过了、到点了、挪过了）的不变。
          · 推迟（{"due_ms":…}）：到那时再响。已经挪到这个时刻的不变，响过了也不再响一遍。重复的只影响这一次（retime.postpone）；
            整条取消了的重复提醒不会因为推迟又回来。
        取消、到点以前改时间：同一个事务里另写一条更正记录（记在入口名下，corrections.py；reason 是取消时写的原因）。"""
        with self.reminder_lock, self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))     # 查“删了没有”到写进去之间删不进来
            authority.device(conn, device_id)
            if conn.execute("SELECT 1 FROM tombstones WHERE source_id = %s AND kind = %s AND ext_id = %s",
                            (SOURCE, REMINDER, rid)).fetchone():
                raise Api(410, "erased", "这个提醒已经彻底删了（local-helper erase）")
            h = ledger.head(conn, REMINDER, rid)
            if h is None:
                raise Api(404, "not_found", "没有这个提醒")
            p, now = h["payload"], ledger.now_ms()
            if "skip" in want and not p.get("repeat"):
                raise Api(400, "bad_request", "只有重复的提醒能跳过下一次")
            here = _at(now).astimezone(when.zone(p["tz"]))
            change = retime.pressed(p, want, here)
            if not change:
                return ledger.reminder_obj(h)
            if "skip" in want:
                authority.require(conn, "skip")
            elif "due_ms" in want:
                authority.require(conn, "move")
            elif want.get("status") == "cancelled":
                authority.require(conn, "cancel")
            c = None
            if "skip" not in want and not (p.get("repeat") and "due_ms" in want and retime.waiting(p)):     # 响过以后推后那一次：正常用
                c = corrections.of_reminder(conn, p, change, {"by": "app", "device_id": device_id}, reason, now, **(
                    {"scope": corrections.ONCE, "after": when.day_time(_at(want["due_ms"]).astimezone(here.tzinfo), here)}
                    if "repeat" in change else {}))
            (seq,) = ledger.append(conn, self.ctx.blobs, device_id,
                                   [ledger.record(REMINDER, rid, {**p, **change}, now)], self.s.max_batch_bytes)
            if c:                                    # 更正记录记在入口名下（和别的它写的记录一样）
                ledger.append(conn, self.ctx.blobs, SERVER, [c], self.s.max_batch_bytes)
                consent.typed(conn, self.ctx.blobs, self.s.max_batch_bytes, consent.Typed(c["kind"], c["ext_id"]))
            row = ledger.by_seq(conn, seq)
        self.catch_up()
        return ledger.reminder_obj(row)

    # 撤销“改了”（第 3.11 节）、答“以后都这样吗”（第 3.12 节）

    async def do_correction(self, caller: Caller, reply: Reply, body: dict, receive, cid: str) -> None:
        if body != {"status": "undone"}:
            raise Api(400, "bad_request", '只能是 {"status":"undone"}（撤销这一处改动，改回原来的）')
        out = await asyncio.to_thread(self._unfix, caller.keyid, cid)
        self.unfilled.set()                           # 回到在用的那一条可能还没填
        await reply.answer(200, {"correction": out})

    def _unfix(self, device_id: str, cid: str) -> dict:
        try:
            return gateway.afresh(lambda: correct.undo(self, cid, device_id))
        except memory.Gone:
            raise Api(410, "erased", "这一处改动（或它改的那条）已经彻底删了（local-helper erase）") from None
        except memory.NotFound:
            raise Api(404, "not_found", "没有这一处改动") from None
        except correct.Changed:
            raise Api(409, "changed", "改完以后这一条又被改过了，没有撤销") from None

    async def do_learn(self, caller: Caller, reply: Reply, body: dict, receive, lid: str) -> None:
        how, line, seen = body.get("answer"), body.get("line"), body.get("seen")
        if not (how in ("yes", "no") and set(body) == {"answer"}
                or how in consent.ANSWERS and set(body) == {"answer", "seen"} and _str(seen)
                or how == "edit" and set(body) == {"answer", "line"} and _str(line) and 0 < len(line.strip()) <= learn.MAX_LINE
                and "\n" not in line):
            raise Api(400, "bad_request", f'三选一：{{"answer":"yes"}}、{{"answer":"no"}}、{{"answer":"edit","line":"改过的一句"}}'
                      f'（一行，最多 {learn.MAX_LINE} 字）；问发不发云端的：{{"answer":"once"、"always"或"never","seen":"你看到的那张问的是哪几类"}}')
        try:
            out = await asyncio.to_thread(self._learn, caller.keyid, lid, how, line and line.strip(), seen)
        finally:
            self.unfilled.set()                       # 学来的一条、读回文件时带进来的（没答成的也先读回了）：补上里面的名字，看有没有别往外说的意思
        await reply.answer(200, {"learn": out})

    def _learn(self, device_id: str, lid: str, how: str, line: str | None, seen: str | None) -> dict:
        """答一次“以后都这样吗”（learn.py）、一个名字是不是隐私（names.py）、发不发云端（consent.py）：问的都是 chat.learn。"""
        with self.pool.connection() as conn:
            about = (consent if consent.questions(conn, lid) else names if names.questions(conn, lid)
                     else learn if learn.heads(conn, " AND r.ext_id = %s", (lid,)) else None)
            if about is None and conn.execute("SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s LIMIT 1",
                                              (SOURCE, LEARN, lid)).fetchone():
                raise Api(410, "erased", "这一次问已经彻底删了（local-helper erase）")
        if about is None:
            raise Api(404, "not_found", "没有这一次问")
        if (about is consent) != (how in consent.ANSWERS):
            raise Api(400, "bad_request", "问发不发云端的答 once、always、never；别的问答 yes、no、edit")
        try:
            if about is consent:
                return consent.answer(self, lid, how, seen, device_id)
            return gateway.afresh(lambda: about.answer(self, lid, how, line, device_id))
        except memory.Gone:
            raise Api(410, "erased", "这一次问已经彻底删了（local-helper erase）") from None
        except memory.NotFound:
            raise Api(404, "not_found", "没有这一次问") from None
        except learn.Answered:
            raise Api(409, "answered", "这一次已经答过了，答的不一样") from None
        except consent.Changed as e:
            raise Api(409, "changed", "这张卡片换过了，问的不是你看到的那几类：没有照你点的办", learn=e.learn, message=e.message) from None

    # 发不发云端（第 3.13 节）：五类此刻的授权，他在 App 里开、关

    async def do_consent(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        if body:
            raise Api(400, "bad_request", "没有参数：五类一次全给")
        await reply.answer(200, await asyncio.to_thread(self._consent))

    def _consent(self) -> dict:
        with self.pool.connection() as conn:
            return {"topics": [consent.obj(x) for x in consent.now(conn).values()], "freshness": self._freshness(conn)}

    async def do_consent_change(self, caller: Caller, reply: Reply, body: dict, receive, topic: str) -> None:
        if topic not in consent.TOPICS:
            raise Api(404, "not_found", f"没有这一类，只有：{'、'.join(consent.TOPICS)}")
        if set(body) != {"send"} or not (body["send"] is None or isinstance(body["send"], bool)):
            raise Api(400, "bad_request", '写成 {"send":true}（以后都发）、{"send":false}（不发）或 {"send":null}（每次先问）')
        x = await asyncio.to_thread(consent.choose, self.memory_files(), topic, body["send"], {"by": "app", "device_id": caller.keyid},
                                    "你在 App「发不发云端」里改的")
        self.unfilled.set()                           # 改以前先读回了文件：里面刚写的还没看过
        await reply.answer(200, consent.obj(x))

    # 手机传文件（第 3.7 节）

    async def do_held(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        shas = body.get("sha256")
        if set(body) != {"sha256"} or not (isinstance(shas, list) and len(shas) <= uploads.MAX_HELD and all(
                isinstance(s, str) and re.fullmatch(r"[0-9a-f]{64}", s) for s in shas)):
            raise Api(400, "bad_request", f'body 写成 {{"sha256":[指纹, …]}}，指纹是 64 位小写十六进制，最多 {uploads.MAX_HELD} 个')
        await reply.answer(200, await asyncio.to_thread(self._held, caller.keyid, shas))

    def _held(self, device_id: str, shas: list[str]) -> dict:
        with self.pool.connection() as conn:
            return uploads.held(conn, self.ctx.blobs, device_id, shas)

    async def do_blob(self, caller: Caller, reply: Reply, body: dict, receive, sha: str) -> None:
        offset, size, mime, data = body.get("offset"), body.get("size"), body.get("mime"), body.get("data")
        if not (set(body) <= {"offset", "size", "mime", "data"} and _int(size, 1, 1 << 62) and _int(offset, 0, 1 << 62)
                and isinstance(data, str) and (mime is None or (_str(mime) and 0 < len(mime) <= 200))):
            raise Api(400, "bad_request", "offset、size 是整数，data 是 base64 的字符串，mime 不写或是字符串")
        if size > uploads.MAX_FILE:
            raise Api(413, "too_large", f"文件 {size} 字节，最多 {uploads.MAX_FILE} 字节")
        if len(data) > (uploads.CHUNK + 2) // 3 * 4:
            raise Api(413, "too_large", f"一块最多 {uploads.CHUNK} 字节")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:                           # binascii.Error 是它的子类；不是 ASCII 的字符串直接是 ValueError
            raise Api(400, "bad_request", "data 不是标准的 base64（带补齐的 =，不换行）") from None
        if not raw or offset + len(raw) > size:
            raise Api(400, "bad_request", "data 是空的，或者 offset 加上这一块超过了 size")
        try:
            status, out = await asyncio.to_thread(uploads.chunk, self.pool, self.ctx.blobs, caller.keyid, sha, offset,
                                                  size, mime, raw)
        except uploads.Refused as e:
            raise Api(e.status, e.error, e.detail, **e.extra) from None
        await reply.answer(status, out)

    # 口述备忘的文字（第 3.8 节）

    async def do_memos(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        ids = body.get("ext_ids")
        if set(body) != {"ext_ids"} or not (isinstance(ids, list) and 1 <= len(ids) <= memos.MAX_IDS and all(
                _str(x) and 0 < len(x) <= 200 for x in ids)) or len(set(ids)) != len(ids):
            raise Api(400, "bad_request", f'body 写成 {{"ext_ids":[备忘的编号, …]}}，1–{memos.MAX_IDS} 个，不重复')
        await reply.answer(200, {"memos": await asyncio.to_thread(self._memos, caller.keyid, ids)})

    def _memos(self, device_id: str, ids: list[str]) -> list[dict]:
        with self.pool.connection() as conn:
            return memos.transcripts(conn, device_id, ids)

    # 手机采集的一批（第 3.6 节）

    async def do_batches(self, caller: Caller, reply: Reply, body: dict, receive) -> None:
        records = body.get("records")
        if set(body) != {"records"} or not isinstance(records, list):
            raise Api(422, "bad_batch", 'body 写成 {"records":[记录, …]}')
        await reply.answer(200, await asyncio.to_thread(self._batch, caller.keyid, records))

    def _batch(self, device_id: str, records: list) -> dict:
        """一条一行交给 ingest.append_batch（检查、版本规则和 8090 是同一套），记在这台设备名下。不收批次头：没有书签，
        t_captured_ms 每条自己带；行号就是第几条。
        引用的文件（blobs）要先传好（第 3.7 节）：没传全回 409 missing_blobs，这批什么都不收。
        有一条不对的、这里不收的回 422，这批什么都不收，bad 里写是哪几条（App 找出来挪进隔离区）；别的错原样抛（App 留着重送）。"""
        raw = b"".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass") + b"\n" for r in records)
        with self.pool.connection() as conn:
            try:
                out = ingest.append_batch(conn, self.ctx.blobs, device_id, ingest.sha256_hex(raw), raw,
                                          self.s.max_batch_bytes, admit=from_phone, header=False)
            except ingest.BatchError as e:
                raise Api(422, "bad_batch", str(e), bad=e.bad) from None
            except ingest.MissingBlobs as e:
                raise Api(409, "missing_blobs", f"引用的 {len(e.missing)} 个文件还没传全：传完再送这一批",
                          missing=e.missing) from None
            uploads.referenced(conn)
        log.info("收到一批采集：%d 条，新的 %d 条，拒收 %d 条", out["records"], out["new"], out["refused"])
        return {k: out[k] for k in ("records", "new", "same", "refused")}

    async def memos(self) -> None:
        """转好的口述备忘一条一条筛（memos.py）。转写写进去时会发新记录的通知，叫醒这里；最多 60 秒看一次。"""
        while True:
            changed = self.changed_event()
            await asyncio.to_thread(self.screen_memos)
            try:
                await asyncio.wait_for(changed.wait(), 60.0)
            except TimeoutError:
                pass

    def screen_memos(self) -> None:
        """筛到没有等着的为止。本地模型连不上：停下，过一会儿再来（交给心跳的系统检查）。哪一步没做成：过几分钟再补那一步，
        先筛别的（memos.screen）；收尾没写成的也一样，告诉用户。筛的时候有东西被删了：正在做的那一步什么都没写；它还在就接着做，
        删的是它就接着下一条。"""
        while (job := memos.next_waiting(self)) is not None:
            try:
                memos.screen(self, job)
            except ModelUnavailable as e:
                self.model_failed(e)
                return
            except gateway.Erased:
                log.info("口述备忘 %s 筛的时候有记录被彻底删了：什么都没写", job["ext_id"])
            except Exception as e:  # noqa: BLE001 —— 后台活：出错告诉用户
                self.job_error("memo", "筛口述备忘", e)
                with suppress(gateway.Erased):       # 它这一刻被彻底删了：不用再试
                    steps.missed(self, job["record_seq"], f"{job['audio_sha256']}/finish", e)

    async def errands(self) -> None:
        """办的事（./do）进了总账的，一条一条读（errands.py）；他在 App、命令行里打的，写在检查清单上的，一句一句认（hear_typed）。有新记录就醒；最多 60 秒看一次。"""
        while True:
            changed = self.changed_event()
            await asyncio.to_thread(self.hear_typed)
            await asyncio.to_thread(self.read_errands)
            try:
                await asyncio.wait_for(changed.wait(), 60.0)
            except TimeoutError:
                pass

    def hear_typed(self) -> None:
        """他打的（consent.listen）、写在检查清单上的（checklist.hear），词没认出来的，问本机模型说没说别往外说。问不成的留着，出自它的不发。"""
        try:
            while (r := consent.unheard(self)) is not None:
                try:
                    consent.listen(self, r)
                except gateway.Erased:
                    log.info("认他打的一句的时候有记录被彻底删了：什么都没写")
            checklist.hear(self)
        except ModelUnavailable as e:
            self.model_failed(e)
        except gateway.Erased:
            log.info("认清单上的一行的时候有记录被彻底删了：什么都没写，下一趟再认")
        except Exception as e:  # noqa: BLE001 —— 后台活：出错告诉用户
            self.job_error("typed", "认你打的一句", e)

    def read_errands(self) -> None:
        """读到没有等着的为止。哪一条没读成：过几分钟再读它，先读别的（errands.read）。"""
        while (r := errands.next_waiting(self)) is not None:
            try:
                errands.read(self, r)
            except ModelUnavailable as e:
                self.model_failed(e)
                return
            except gateway.Erased:
                log.info("办事的记录 %s 读的时候有记录被彻底删了：什么都没写", r["ext_id"])
            except Exception as e:  # noqa: BLE001 —— 后台活：出错告诉用户
                self.job_error("errand", "读办的事", e)
                return

    async def judging(self) -> None:
        """判断哪些名字是隐私（names.py）：本地模型空着就一批一批判；模型忙着、没有要判的、没有东西会发出去的，过一会儿再看。"""
        while True:
            _, wait = await asyncio.to_thread(names.step, self)
            await asyncio.sleep(wait)

    async def reminders(self) -> None:
        """到点的明说的提醒：写一条主动消息，推送。下一个到点时、有新记录时（可能是新提醒）、最多 60 秒醒一次。"""
        while True:
            changed = self.changed_event()
            nxt = await self.quickly(self.fire_due)
            delay = 60.0 if nxt is None else min(60.0, max(0.0, (nxt - ledger.now_ms()) / 1000))
            try:
                await asyncio.wait_for(changed.wait(), delay)
            except TimeoutError:
                pass

    def fire_due(self) -> int | None:
        """明说的提醒（origin asked，包括命令行建的）和口述备忘里听出来的（heard）到点就发，不占名额、不受时段限制。
        推断的跟进归心跳。返回下一个到点的毫秒。
        到点 = 时刻到了、这个时刻还没发过（fired_ms 为空或早于 due_ms）。重复的发完推进到现在之后的下一次（停过一阵、
        错过了几次也只发这一次）；规则用完了（过了截止）就标完成。一条出错：告诉他是哪条，下一分钟再发，别的照常。"""
        self.catch_up()
        looked = ledger.now_ms()
        with self.pool.connection() as conn:
            due = [r["reminder_id"] for r in conn.execute(
                "SELECT reminder_id FROM chat_reminders WHERE origin IN ('asked', 'heard') AND status = 'active'"
                " AND due_ms <= %s"
                " AND (fired_ms IS NULL OR fired_ms < due_ms) ORDER BY due_ms", (looked,))]
        for rid in due:
            try:
                gateway.afresh(lambda: self._fire(rid))      # 这一刻有别的记录被彻底删了：重新读它、马上再来
            except gateway.Erased:                       # 它、它的对话刚好被彻底删了
                pass
            except Exception as e:  # noqa: BLE001 —— 一条发不出去：别的照常
                log.error("提醒 %s 到点，没发成：%s", rid, where(e))
                self.failed(f"reminder:{rid}", "有一条提醒到点了没发成（程序出错），过一分钟再发。在提醒页里看看哪一条到点了还没响。", since=None, seen=set(), anytime=True)
        with self.pool.connection() as conn:             # 没发成的那条还是到点的：不算它，不然一直空转
            return conn.execute("SELECT min(due_ms) AS m FROM chat_reminders WHERE origin IN ('asked', 'heard')"
                                " AND status = 'active' AND due_ms > %s"
                                " AND (fired_ms IS NULL OR fired_ms < due_ms)", (looked,)).fetchone()["m"]

    def _fire(self, rid: str) -> None:
        with self.reminder_lock:
            with self.pool.connection() as conn:
                since = erase.ledger_top(conn)
                h, now = ledger.head(conn, REMINDER, rid), ledger.now_ms()
                seen = consent.reminded_in(conn, [rid])[rid]
            p = h and h["payload"]
            if not p or p["status"] != "active" or p["due_ms"] > now or (p["fired_ms"] or 0) >= p["due_ms"]:
                return
            new = {**p, "fired_ms": now}
            if p.get("repeat"):
                nxt = when.next_time(p["repeat"], p["tz"], _at(now))
                new.update({"due_ms": ledger.ms(nxt)} if nxt else {"status": "done", "done_by": "repeat_end"})
            planned = when.day_time(_at(p["due_ms"]).astimezone(when.zone(p["tz"])), _at(now))
            late = f"（原定 {planned}）" if now - p["due_ms"] >= LATE else ""
            self.say(p["conversation_id"], "reminder", f"提醒：{p['text']}{late}", f"{p['text']}{late}", since=since, seen=seen, reminder_id=rid,
                     rang=now, also=[ledger.record(REMINDER, rid, new, now)], anytime=True)
        log.info("提醒到点：%s", rid)

    # ───────────── 主动：说一句、出错、心跳 ─────────────

    def write(self, recs: list[dict], *, since: int | None, conv: str | None = None, message_id: str | None = None,
              memo: dict | None = None, step: tuple[str, dict] | None = None, errand: int | None = None,
              reminder_id: str | None = None, typed: consent.Typed | None = None, watch=None) -> list[int]:
        """入口自己写的一批（记在 dev_secretary 名下），写完投影器 chat 追上。返回写进去的编号（拒收的不在里面）。
        since：写这批以前最早从总账读东西那一刻的最大编号（erase.ledger_top，读以前取）；这以后有记录被彻底删了：不写，抛
        gateway.Stale，重新读了再来。None：这批里没有一个字是从总账读来的、照读来的东西答的。每个调用方都要说。
        conv、message_id：这批属于这个对话（这一轮你发的那句）。它已经彻底删了（erase.py）：不写，抛 gateway.Erased。
        memo：这批是从这条口述备忘（这一版）筛出来的（memos.py）：这一版已经删了一样不写；写的同时记下做成了哪一步（step），
        没有 step 且带 audit.memo 是整条筛完了；单独通知暂停外发也复核来源（memos.claim）。
        errand：这批是从办事的这一条记录（它的 seq）写出来的（errands.py）：同上，处理过了记在 errand_seen。
        reminder_id：这批是因为这条提醒写的（到点发的消息、跟进的结论和留底）：这条提醒已经彻底删了（拒收名单里有它：
        删了它所在的对话、它出自的备忘、或者 --turns 删了建它的那一轮）一样不写。“秘书”对话本身不会删，只能靠这个认。
        typed：这批里有他打的一句（哪一条，那一句），写了就认（consent.typed）。
        和写在同一个事务里、拿着收件的锁查：删除命令也拿这把锁，查完到写进去之间删不进来。先查它自己删了没有，再查 since：
        抛的是 Stale 就是它自己还在，值得重来。"""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            if conv and self._gone(conn, conv, message_id):
                raise gateway.Erased(conv)
            if reminder_id and conn.execute("SELECT 1 FROM tombstones WHERE source_id = %s AND kind = %s AND ext_id = %s",
                                            (SOURCE, REMINDER, reminder_id)).fetchone():
                raise gateway.Erased(reminder_id)
            if errand is not None:
                errands.claim(conn, errand)
            if since is not None and erase.wiped(conn, since):
                raise gateway.Stale("读过以后有记录被彻底删了")
            from . import watches
            watches.claim(conn, watch, recs, since, self.now(), self.s, self.ctx.blobs)
            for r in recs:
                if r["kind"] == PROACTIVE and r["payload"]["reason"] == "made" and again.said(
                        conn, r["payload"]["conversation_id"], r["payload"]["turn"]):
                    return []
                if r["kind"] == PROACTIVE and r["payload"]["reason"] in ("heartbeat", "followup", "learn"):
                    heartbeat.authorize(conn, self.now(), r["payload"]["reason"],
                                        default_hours=heartbeat.hours(self.s) if watch is not None else None)
            seqs = kernel.background(conn, self.ctx.blobs, recs, self.s.max_batch_bytes, message_id=message_id, memo=memo, step=step)
            if watch is not None:
                changes.verify(conn, recs, seqs)
            if typed is not None:
                consent.typed(conn, self.ctx.blobs, self.s.max_batch_bytes, typed)
        self.catch_up()
        return seqs

    @staticmethod
    def _gone(conn, conv: str, message_id: str | None = None, turn: int | None = None) -> bool:
        """这个对话、你发的这一句、这一轮，有一样已经彻底删了：按身份删的记进 tombstones（erase.py），以后再送来也拒收。"""
        return bool(conn.execute(
            "SELECT 1 FROM tombstones WHERE (source_id = %s AND ((kind = %s AND ext_id = %s) OR (kind = %s AND ext_id = %s)))"
            " OR (source_id = %s AND kind = %s AND ext_id = %s) LIMIT 1",
            (SOURCE, CONVERSATION, conv, MESSAGE, message_id or "", GW_SOURCE, TURN,
             f"{conv}/{turn}" if turn else "")).fetchone())

    def _check(self, conv: str, turn: int | None = None) -> None:
        with self.pool.connection() as conn:
            if self._gone(conn, conv, turn=turn):
                raise Api(410, "erased", "这个对话（或这一轮）已经彻底删了（local-helper erase）")

    async def drop_erased(self) -> None:
        """有新记录（可能是删除记录）：内存里的轮次（在跑的、结束不到 10 分钟的）所在的对话或这一轮已经彻底删了的，
        在跑的马上停下（网关不再写，流里出 erased），结束了的事件扔掉（里面有回答的原文）。"""
        runs = list(self.runs.items())

        def gone() -> set:
            with self.pool.connection() as conn:
                return {k for k, r in runs if self._gone(conn, r.conversation, r.message_id, r.turn)}
        for key in await asyncio.to_thread(gone):
            run = self.runs.get(key)
            if run is not None and run.end is None:
                run.abort.fire()
            elif run is not None:
                del self.runs[key]

    def say(self, conv: str, reason: str, text: str, summary: str, *, since: int | None, seen: set[consent.Source], reminder_id: str | None = None,
            extra: dict | None = None, also: list[dict] = (), memo: dict | None = None, errand: int | None = None,
            message_id: str | None = None, push: bool = True, quiet: bool = False, rang: int | None = None, anytime: bool = False,
            watch=None) -> str:
        """秘书主动发一条（在后台线程里调）：写 chat.proactive（“秘书”对话第一次用时先写它的 chat.conversation），
        also 里的记录（比如提醒的新版本、看清单的留底）同一批写；写成了才推送（summary 是推送里、Mac 弹的通知上的摘要；push=False 不推）。
        quiet：同一件事另有一条会告诉他（那一轮的结果，_tell），这一条不推，在 Mac 上也不弹；还是算未读。
        返回消息编号（message_id：调用方事先定好的，also 里要引用它时给）。since、memo、errand 见 write。
        seen：这句话出自哪里（secretary/consent.py）：写它的时候给模型看过的、抄进去的每一样，和它们自己的出处，记在消息上：发不发得出去
        照它算。空的：里面没有他的话、他的资料。每个调用方都要说。
        rang：到点的提醒响的那一刻（提醒的 fired_ms），记在消息上（rang_ms）：推送没送成要接着送（push.py）。
        anytime：他自己定了这个时候的（到点的提醒）。别的，他说过几点到几点别找他的，那时候只写进对话，不推送；说过别主动找他的，什么时候都不推送；后台的毛病（job_failed）
        他没说过也只在平常找他的时段里推送。"""
        mid, t = message_id or str(uuid.uuid4()), int(self.now().timestamp() * 1000)
        with self.say_lock:
            with self.pool.connection() as conn:     # “秘书”对话被彻底删过也还在：删除只清空内容，不删它这一条
                first = conv == INBOX and ledger.head(conn, CONVERSATION, INBOX) is None
            recs = [ledger.record(CONVERSATION, INBOX, {"conversation_id": INBOX, "title": INBOX_TITLE}, t)] if first else []
            self.write([*recs, ledger.record(PROACTIVE, mid, {
                "conversation_id": conv, "message_id": mid, "text": text, "summary": summary, "reason": reason,
                "reminder_id": reminder_id, "seen": consent.pack(seen), **({"rang_ms": rang} if rang else {}), **({"quiet": True} if quiet else {}), **(extra or {})}, t), *also], since=since,
                conv=None if conv == INBOX else conv, memo=memo, errand=errand, reminder_id=reminder_id, watch=watch)
        push = push and not quiet
        if push and not anytime:
            lim = heartbeat.limits(self, self.now().date())
            push = lim.daily > 0 and (heartbeat.in_window(lim.window, self.now()) or not (lim.window_way.habit or reason == "job_failed"))
        if push:
            options = {}
            if watch is not None:
                from . import watches
                options = dict(fixed=True, still=lambda: watches.still(self, watch, mid))
            self.loop.call_soon_threadsafe(lambda: self.spawn(self.pusher.send(
                "proactive", conv, mid, banner_title(reason), summary, (reminder_id, rang) if rang else None, **options)))
        log.info("主动发了一条：%s %s", reason, mid)
        return mid

    def failed(self, key: str, text: str, *, since: int | None, seen: set[consent.Source], anytime: bool = False, quiet: bool = False) -> bool:
        """出了一次事（后台任务出错、有记录没处理成、推送被拒）：在“秘书”对话里说一句（job_failed，不占名额）。同一个问题（key）
        一个本地日只说一次。返回这次说没说。看得出好没好的毛病（本地模型用不了……）归 outages.py。since 见 write，seen、anytime、quiet 见 say：
        text 里有从总账读来的字的给，没有的写 None、空的。"""
        now = self.now()
        with self.fail_lock:
            with self.pool.connection() as conn:
                if conn.execute("SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
                                " AND erased_by IS NULL AND payload->>'reason' = 'job_failed' AND payload->>'problem' = %s"
                                " AND t_event >= %s"
                                " LIMIT 1", (SOURCE, PROACTIVE, SERVER, key, heartbeat.day_start(now))).fetchone():
                    return False
            self.say(INBOX, "job_failed", text, re.split(r"[，。]", text, maxsplit=1)[0][:60], since=since, seen=seen, extra={"problem": key}, anytime=anytime, quiet=quiet)
            return True

    def resend(self, conv: str, turn: int, why: dict) -> None:
        """先只在本机答的一轮，他点了发（consent.answer）：后台线程里发给云端重答（gateway.resend）。这一轮已经在重答：不再起一个。
        没发成：卡片回到可以再点的样子（consent.reopen），出错的在“秘书”对话里另说一句。成没成都告诉他（_tell；几点都说，是他刚点的）。"""
        def run() -> None:
            try:
                gateway.Gateway(self.pool, self.ctx, self.cloud, self.s, SERVER, assistant=self.assistant).resend(
                    conv, turn, why, gone=lambda conn: self._gone(conn, conv))
            except gateway.Erased:
                log.info("对话 %s 第 %d 轮：发给云端重答时被彻底删了，停下", conv, turn)
            except Exception as e:  # noqa: BLE001 —— 后台活：出错告诉用户（这一轮的回答还是本机的，留底里有出错的原因）
                self.job_error("resend", "发给云端重答", e, quiet=True)
            try:
                with self.pool.connection() as conn, conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
                    consent.reopen(self, conn, why["learn_id"])
                    self.resending.discard((conv, turn))        # 还拿着锁：他再点的那一下（consent.answer）看到的卡片和这里是一致的
            finally:
                self.resending.discard((conv, turn))
            self.loop.call_soon_threadsafe(lambda: self.spawn(self._tell(conv, turn, wait=True)))
            self.loop.call_soon_threadsafe(self.unfilled.set)       # 发以前读回了文件：里面刚写的还没看过的，看完他再点才发得出去
            self.catch_up()
        with self.resend_lock:
            if (conv, turn) in self.resending:
                return
            self.resending.add((conv, turn))
        threading.Thread(target=run, name=f"resend {conv}/{turn}", daemon=True).start()

    def job_error(self, name: str, label: str, e: BaseException, quiet: bool = False) -> None:
        """后台活出错。本地模型连不上的不马上说（常驻任务重启后头 10 分钟本来就连不上），交给心跳：连不上超过 30 分钟才说。quiet 见 say。"""
        if isinstance(e, ModelUnavailable):
            log.warning("%s：本地模型用不了：%s", label, str(e)[:300])
            self.model_failed(e)
            return
        log.error("%s 出错：%s", label, where(e))
        self.failed(f"job:{name}", f"{label}出错了：{self.gist(e)}，这一次没做成。详细的在 secretary.log 和总账的留底里。", since=None, seen=set(), quiet=quiet)

    @staticmethod
    def gist(e: BaseException) -> str:
        """给他看的出错原因：哪一种错。不带异常的原文（里面可能有模型的回答、网址、堆栈）。"""
        if isinstance(e, ContextLimit) or isinstance(e, Conflict) and e.result.code == "context_limit":
            return "本次上下文超出配置的预算"
        return ("不知道在用哪个本地模型" if isinstance(e, ModelChoiceUnreadable) else "本地模型没有动静了" if isinstance(e, Silent)
                else "本地模型连不上" if isinstance(e, ModelUnavailable) else "太长，本地模型不收" if isinstance(e, TooLong)
                else "本地模型没答完这个请求" if isinstance(e, Interrupted) else "本地模型不收这个请求" if isinstance(e, Rejected) else "本地模型的回答断在半截" if isinstance(e, CutOff)
                else "本地模型的回答格式不对" if isinstance(e, BadAnswer) else "数据库出错" if isinstance(e, psycopg.Error)
                else f"程序出错（{type(e).__name__}）")

    def step_failed(self, label: str, seq: int, step: str, e: BaseException) -> dict:
        """后台的一步没做成：记一次（steps.missed），返回那一行。"""
        log.error("%s（记录 %d）有一步没做成：%s", label, seq, where(e))
        return steps.missed(self, seq, step, e)

    def asking(self, part: Callable[[], Any], tries: int = 1) -> Any:
        """跑一段要问本地模型的后台活（inference.asking）。模型真的断了，抛 ModelUnavailable：整个活停下等它好；是这一件的事，抛 BadAnswer（不收的、
        没答完的是它的子类 Rejected，说明模型好着）：这一件记成没做成，别的接着做。"""
        try:
            return asking(self.assistant, part, tries)
        except Rejected:
            self.model_ok()
            raise

    def model_ok(self) -> None:
        self.model_down = self.no_choice = None

    def model_failed(self, e: BaseException) -> None:
        if isinstance(e, ModelChoiceUnreadable):
            self.no_choice = self.no_choice or self.now()
        else:                                          # 问到模型了：在用哪个型号读得出来
            self.no_choice, self.model_down = None, (self.model_down[0] if self.model_down else self.now(), str(e)[:300])

    async def heartbeats(self) -> None:
        """每 30 分钟一次（整点、半点）。"""
        while True:
            await asyncio.sleep(self.beat - time.time() % self.beat)
            await self.heartbeat()

    async def heartbeat(self, beat_id: str | None = None) -> None:
        """心跳一次（测试直接调）。beat_id：local-helper secretary beat 叫的（不看时段，结果的 audit.beat 用这个编号）。
        同一时间只跑一次心跳。"""
        def run() -> None:
            with self.beat_lock:
                heartbeat.beat(self, self.now(), force=beat_id is not None, beat_id=beat_id)
        await asyncio.to_thread(run)

    async def warm(self) -> None:
        """让向量模型算一个很短的字符串：Ollama 闲 5 分钟就把它卸掉，重新加载要 5 秒。出错只记一行（系统检查会看向量投影器）。"""
        t0 = time.monotonic()
        try:
            await asyncio.to_thread(self.ctx.embedder.embed_query, "你好")
            log.info("向量模型热好了：%d 毫秒", (time.monotonic() - t0) * 1000)
        except Exception as e:  # noqa: BLE001
            log.warning("向量模型热身失败：%s", where(e))
        finally:
            self.warming = False

    async def forever(self, name: str, coro) -> None:
        """一直跑的后台循环：出错记一行（不记内容），整个进程退出，launchd 把它重新拉起来。"""
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.error("后台循环“%s”出错，退出让 launchd 重新拉起来：%s", name, where(e))
            self.die()

    # ───────────── 投影、启动、通知 ─────────────

    def catch_up(self) -> None:
        """投影器 chat 追到日志末尾（入口读那三张表之前、写完记录之后）。"""
        run_all(self.pool, self.ctx, [self.chat])

    def recover(self) -> list[tuple[str, int]]:
        """上次没答完的轮次（有 chat.message，没有 done 或 failed 版）：补写一版 failed，error 写 interrupted。
        他点了发、发给云端重答到一半的：写上断了，不补发（consent.restarted）。返回有了结果、还没告诉他的每一轮（told.untold）。
        补的那一版照前一版抄：从读到写都拿着收件的锁，中间删不进来。"""
        self.catch_up()
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            if first := told.begin(conn) + consent.judged_before(conn) + learn.counted_before(conn):
                ledger.append(conn, self.ctx.blobs, SERVER, first, self.s.max_batch_bytes)
            for t in conn.execute("SELECT conversation_id, turn, message_id FROM chat_turns WHERE status IS NULL OR status = 'sent'").fetchall():
                self._cut_short(conn, t["conversation_id"], t["turn"], t["message_id"])
                log.warning("入口重启前没答完：%s 第 %d 轮，补写了 interrupted", t["conversation_id"], t["turn"])
            if again := consent.restarted(self, conn):
                log.warning("入口重启前没发完：%d 轮发给云端重答，写上了断了，没有补发", again)
        self.catch_up()
        with self.pool.connection() as conn:
            return told.untold(conn)

    def _interrupt(self, conv: str, turn: int, mid: str, error: str = "interrupted", code: str = "interrupted") -> bool:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
            wrote = self._cut_short(conn, conv, turn, mid, error, code)
        self.catch_up()
        return wrote

    def _cut_short(self, conn, conv: str, turn: int, mid: str, error: str = "interrupted", code: str = "interrupted") -> bool:
        """没有结果的一轮补写一版 failed，和网关自己写的一个结构（gateway.blank_turn）；已经写过发出去的那一版的照那一版，只改状态。
        已经有结果的、彻底删了的不写（调用方在事务里、拿着收件的锁）。返回写了没有。"""
        h = ledger.turn_head(conn, conv, turn)
        if h and h["payload"]["status"] != "sent" or self._gone(conn, conv, mid, turn):
            return False
        q = ledger.head(conn, MESSAGE, mid)
        p = ({**h["payload"], "cloud_called": ledger.cloud_called(h["payload"])} if h else
             gateway.blank_turn(conv, turn, q["payload"]["text"], q["device_id"], self.assistant, self.cloud))
        if not h:
            inputs.stored(q["payload"]).stamp(p)
        self._turn_version(conn, {**p, "status": "failed", "error": error, "error_code": code}, (h or q)["t_event"])
        return True

    def _turn_version(self, conn, p: dict, t_event: datetime) -> None:
        """替网关写一轮的一版（记在它名下：读历史时认它）。"""
        ledger.append(conn, self.ctx.blobs, GATEWAY, [ledger.record(TURN, f"{p['conversation']}/{p['turn']}", p, ledger.ms(t_event),
                                                                    source=GW_SOURCE)], self.s.max_batch_bytes)

    async def uploads_gc(self) -> None:
        """启动时和之后每小时：清掉传到一半一天没有新的一块的文件（uploads.gc）。"""
        while True:
            await asyncio.to_thread(uploads.gc, self.pool, self.ctx.blobs)
            await asyncio.sleep(3600)

    async def rotate_daily(self) -> None:
        while True:
            await asyncio.sleep(86400)
            await asyncio.to_thread(self.keys.rotate)

    def listen(self) -> None:
        """后台线程：等数据库的通知，交给事件循环。连接断了（数据库重启）：整个进程退出，launchd 重新拉起来。"""
        try:
            with psycopg.connect(self.s.dsn, autocommit=True) as conn:
                conn.execute("LISTEN local_helper_records")
                conn.execute("LISTEN local_helper_secretary")
                while not self.stopping.is_set():
                    for n in conn.notifies(timeout=1.0):
                        self.loop.call_soon_threadsafe(self.notified, n.channel, n.payload)
        except Exception as e:  # noqa: BLE001
            log.error("等数据库通知的连接断了，退出让 launchd 重新拉起来：%s", where(e))
            self.die()

    def changed_event(self) -> asyncio.Event:
        """下一次有新记录时会 set 的事件。"""
        if not hasattr(self, "_changed"):
            self._changed = asyncio.Event()
        return self._changed

    def notified(self, channel: str, payload: str) -> None:
        if channel == "local_helper_records":
            old, self._changed = self.changed_event(), asyncio.Event()
            old.set()
            if self.runs:
                self.spawn(self.drop_erased())
            for ls in self.listeners.values():
                for lis in ls:
                    if lis.poll:
                        lis.wake.set()
        elif payload == "revoke":
            self.spawn(self.forever("断开吊销的设备", self.cut_revoked()))      # 查不成就退出：连接全断
        elif payload == "keys":
            self.keys.load()
            log.info("重新读了钥匙：网关钥匙 %s，推送发件钥匙 %s", [k.id for k in self.keys.ohttp], [k.id for k in self.keys.push])
        elif payload.startswith("beat:"):
            log.info("命令行让跑一次心跳")
            self.spawn(self.heartbeat(payload.removeprefix("beat:")))
        elif payload.startswith("push-test:"):
            self.spawn(self.pusher.send("proactive", INBOX, payload.removeprefix("push-test:"), "秘书",
                                        "这是一条测试推送。"))

    async def cut_revoked(self) -> None:
        """吊销立刻生效：这台设备开着的连接（长轮询、流式回答、接着收）马上断，办到一半的请求不给它回答；它传到一半的、
        传完还没有记录引用的文件删掉。"""
        self.spawn(asyncio.to_thread(uploads.gc, self.pool, self.ctx.blobs))
        for d in await self.quickly(self._revoked, [d for d, ls in self.listeners.items() if ls]):
            for lis in self.listeners[d]:
                lis.revoked = True
                lis.wake.set()
            log.info("吊销：断开了 %s 的 %d 条连接", d, len(self.listeners[d]))

    def _revoked(self, device_ids: list[str]) -> list[str]:
        with self.quick_pool.connection() as conn:
            return [r["device_id"] for r in conn.execute(
                "SELECT device_id FROM devices WHERE device_id = ANY(%s) AND revoked_at IS NOT NULL", (device_ids,))]

    @asynccontextmanager
    async def listening(self, caller: Caller, receive, *, poll: bool = False):
        """要等着的请求：另起一个任务等 App 断开；poll：来了新记录也叫醒它。"""
        lis = caller.lis
        lis.poll = poll

        async def watch() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass
            lis.gone = True
            lis.wake.set()
        task = asyncio.get_running_loop().create_task(watch())
        try:
            yield lis
        finally:
            task.cancel()


def create_app() -> Entrance:
    """uvicorn --factory 用：照 .env 起。"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    threading.excepthook = lambda a: log.error("后台线程 %s 出错：%s", a.thread and a.thread.name, where(a.exc_value))
    return Entrance(Settings.from_env())
