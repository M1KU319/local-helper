"""推送（docs/秘书接口.md 第 4 节）：入口直连 Apple 的推送服务（APNs），中间没有别人的中转。

  · 载荷：明文 JSON 补到正好 1024 字节，用 HPKE auth 模式加密给这台 iPhone 的推送公钥（wire.seal_push），
    Apple 只看到 1040 字节的密文和占位字“有新消息”。
  · APNs：每个环境（sandbox / production）一条 HTTP/2 连接一直复用；JWT 用 ES256 签（.p8 钥匙），
    用之前看 iat：超过 50 分钟换新的。Apple 回 403 ExpiredProviderToken / InvalidProviderToken：换一个新的再试一次。
  · 横幅、锁屏上的那一句每次送以前现定（kept.banner）：出自他说过别往外说的、一轮的回答里说到了的，只写「有一件事要跟你说」。
  · 每发一次（包括重试）记一版 push.sent（ext_id 是 apns-id），发之前（包括重试）再查一次设备和令牌都没吊销、这条消息没被彻底删。
    等 Apple 回的这一会儿删了的：回执照记（发到哪台、回了什么），不带标题、摘要和消息的编号。
    标题和摘要（真送出去的那一句）记成 alert_title、alert_body：叫 title、body 会被检索投影器收进去，和主动消息重复。
  · Apple 回的错按第 4.4 节的表处理：令牌作废、换 JWT 重试一次、429 过 60 秒再试、5xx 过 15 分钟再试且间隔翻倍、
    过了 apns-expiration 不再试；其他（包括连不上）不重试，记下原因。等着再试的只在内存里（tasks）：等的时候入口停了就不试了，
    心跳看得出最后一次不是 200、又没有人在等着再试，说一句没送到（heartbeat.Health）。
  · 一轮的结果（still）：连不上也再试，隔 30 秒，之后翻倍、最多隔 1 小时；每次再试以前看一眼还要不要告诉他。一台都没送到的不算告诉过
    （server._tell），入口重启接着送。也带 apns-collapse-id：送成了、回执没收到的再送一遍，手机上只留一条。
  · 到点的提醒（rang：响的那一刻）另有一套：连不上、5xx 过 30 秒、1、2、5、10 分钟再送，到响了半小时为止；每次送以前再看一眼，
    响的那一次还在等他（没标完成、没推迟、没取消、没删）才送。入口重启：半小时内响过、还没有一次送成的，启动时接着送（unsent）。
    送成了、回执没收到的会再送一遍：apns-collapse-id 用消息的编号，手机上只留一条。
只有入口发推送（local-helper secretary push-test 也是让入口发），JWT 的换新节奏只在一个进程里算。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from pathlib import Path
from typing import Callable

import httpx
import jwt
from psycopg_pool import ConnectionPool

from ..blobstore import BlobStore
from ..config import Settings
from ..ingest import LEDGER_LOCK
from ..projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from . import PROACTIVE, PUSH_SENT, REMINDER, SERVER, SOURCE, kept, ledger, wire
from .keys import Keys

HOSTS = {"sandbox": "https://api.sandbox.push.apple.com", "production": "https://api.push.apple.com"}
DEAD = {(400, "BadDeviceToken"), (400, "DeviceTokenNotForTopic"), (410, "Unregistered"), (410, "ExpiredToken")}
RENEW = {(403, "ExpiredProviderToken"), (403, "InvalidProviderToken")}
APNS_MAX = 4096
RING_WAITS = (30.0, 60.0, 120.0, 300.0, 600.0)     # 到点的提醒没送成：过这么久再送，之后一直隔最后这么久
RING_FOR = 1800.0                                  # 响了这么久还没送成：不送了
AWAY_WAIT, AWAY_MAX = 30.0, 3600.0                 # 一轮的结果，连不上 Apple：过这么久再送，之后翻倍，最多隔这么久
log = logging.getLogger("local_helper.secretary")


class Apns:
    def __init__(self, team_id: str, topic: str, keys: dict[str, tuple[str, str]], *,
                 hosts: dict[str, str] | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 clock=time.time):
        """keys：环境 → （Key ID，.p8 文件）。"""
        self.team_id, self.topic, self.clock = team_id, topic, clock
        self.keys = {env: (kid, Path(path).read_text()) for env, (kid, path) in keys.items()}
        hosts = hosts or HOSTS
        self._http = {env: httpx.AsyncClient(base_url=hosts[env], http2=True, transport=transport,
                                             timeout=httpx.Timeout(30.0, connect=10.0)) for env in self.keys}
        self._jwt: dict[str, tuple[str, float]] = {}

    def token(self, env: str, *, renew: bool = False) -> str:
        """满 50 分钟换新的。renew（Apple 说这个不行）：满 20 分钟就换，不到的还用原来的——换得太勤 Apple 也拒收。"""
        now = self.clock()
        have = self._jwt.get(env)
        if have and now - have[1] < (20 if renew else 50) * 60:
            return have[0]
        kid, pem = self.keys[env]
        tok = jwt.encode({"iss": self.team_id, "iat": int(now)}, pem, algorithm="ES256", headers={"kid": kid})
        self._jwt[env] = (tok, now)
        return tok

    async def post(self, env: str, device_token: str, apns_id: str, expiration: int, payload: bytes, *,
                   renew: bool = False, collapse: str | None = None) -> tuple[int | None, str | None]:
        """（HTTP 状态，Apple 的 reason）。连不上：（None，错误原文）。collapse：同一个编号的几条，手机上只留最后一条。"""
        headers = {"authorization": f"bearer {self.token(env, renew=renew)}", "apns-push-type": "alert",
                   "apns-topic": self.topic, "apns-priority": "10", "apns-expiration": str(expiration),
                   "apns-id": apns_id, **({"apns-collapse-id": collapse} if collapse else {})}
        try:
            r = await self._http[env].post(f"/3/device/{device_token}", content=payload, headers=headers)
        except httpx.HTTPError as e:
            return None, f"{type(e).__name__}: {e}"[:500]
        if not r.content:
            return r.status_code, None
        try:
            return r.status_code, r.json().get("reason")
        except ValueError:                          # 回的不是 JSON（比如中间的代理回了网页）：原样记一段
            return r.status_code, f"回答不是 JSON：{r.text[:200]}"

    async def close(self) -> None:
        for c in self._http.values():
            await c.aclose()


def make_apns(s: Settings) -> Apns | None:
    """没配 Team ID 或 bundle id：None，不发推送。每个环境配了 Key ID 和 .p8 才发。"""
    keys = {env: (kid, path) for env, kid, path in (
        ("sandbox", s.apns_key_id_sandbox, s.apns_key_file_sandbox),
        ("production", s.apns_key_id_production, s.apns_key_file_production)) if kid and path}
    if not (s.apns_team_id and s.apns_topic and keys):
        return None
    return Apns(s.apns_team_id, s.apns_topic, keys)


class Pusher:
    def __init__(self, pool: ConnectionPool, blobs: BlobStore, keys: Keys, apns: Apns | None, max_bytes: int, assistant, *,
                 wait_429: float = 60, wait_5xx: float = 900, on_error=None):
        """assistant：取当前本机助手，看一轮的回答里说没说到他说过别往外说的事。on_error(异常)：一次推送任务出错（不是 Apple 拒了，是这里的代码出错）时调，入口拿它在“秘书”对话里说一句。"""
        self.pool, self.blobs, self.keys, self.apns, self.max_bytes = pool, blobs, keys, apns, max_bytes
        self.assistant, self.wait_429, self.wait_5xx, self.on_error = assistant, wait_429, wait_5xx, on_error
        self.tasks: dict[asyncio.Task, tuple[str, str]] = {}         # 正在送、等着再送的：哪条消息、哪台设备。只在内存里，重启就没有了

    def targets(self) -> list[dict]:
        """登记了有效令牌、没吊销的 iPhone。"""
        with self.pool.connection() as conn:
            return conn.execute(
                "SELECT d.device_id, d.push_pub, d.push_k, t.id AS token_id, t.token, t.env FROM devices d"
                " JOIN push_tokens t ON t.device_id = d.device_id AND t.invalid_at IS NULL"
                " WHERE d.platform = 'ios' AND d.revoked_at IS NULL AND d.push_pub IS NOT NULL ORDER BY d.device_id"
            ).fetchall()

    def unsent(self) -> list[dict]:
        """半小时以内响过的提醒（到点发的那条主动消息），和已经送到了哪几台（got）。"""
        with self.pool.connection() as conn:
            return conn.execute(
                "SELECT m.payload AS p, ARRAY(SELECT s.payload->>'device_id' FROM records s WHERE s.source_id = m.source_id AND s.kind = %s"
                "  AND s.erased_by IS NULL AND s.payload->>'message_id' = m.ext_id AND s.payload->>'status' = '200') AS got"
                " FROM records m WHERE m.source_id = %s AND m.kind = %s AND m.device_id = %s AND m.erased_by IS NULL"
                " AND m.payload->>'reason' = 'reminder' AND (m.payload->>'rang_ms')::bigint > %s ORDER BY m.seq",
                (PUSH_SENT, SOURCE, PROACTIVE, SERVER, ledger.now_ms() - RING_FOR * 1000)).fetchall()

    def ringing(self, reminder_id: str, rang: int) -> bool:
        """rang 那一刻响的那一次还在等他：没标完成、没推迟、没取消、没删，后面也没有再响。"""
        with self.pool.connection() as conn:
            h = ledger.head(conn, REMINDER, reminder_id)
        p = h and h["payload"]
        return bool(p) and p["fired_ms"] == rang and (p.get("done_ms") or 0) < rang and (
            p["status"] == "active" or p.get("done_by") == "repeat_end")

    async def send(self, type_: str, conversation_id: str, message_id: str, title: str, body: str,
                   ring: tuple[str, int] | None = None, got: list[str] = (), fixed: bool = False,
                   still: Callable[[], bool] | None = None) -> list[asyncio.Task]:
        """推给所有 iPhone；每台一个后台任务（重试在任务里等），结果是送到了没有（Apple 回了 200）。
        ring：到点的提醒（哪一条，响的那一刻）。got：已经送到了的几台，不再送。fixed：body 是写死的一句，里面没有他的字，照写。
        still：一轮的结果，此刻还要不要告诉他（在线程里调）。"""
        if self.apns is None:
            log.info("没配 APNs，不发推送（%s %s）", type_, message_id)
            return []
        out = []
        for t in await asyncio.to_thread(self.targets):
            if t["device_id"] in got:
                continue
            task = asyncio.get_running_loop().create_task(
                self._deliver(t, type_, conversation_id, message_id, title, body, ring, fixed, still))
            self.tasks[task] = message_id, t["device_id"]
            task.add_done_callback(self._done)
            out.append(task)
        return out

    def _done(self, task: asyncio.Task) -> None:
        del self.tasks[task]
        if not task.cancelled() and task.exception() is not None and self.on_error:
            self.on_error(task.exception())

    def _alive(self, t: dict) -> bool:
        with self.pool.connection() as conn:
            return bool(conn.execute(
                "SELECT 1 FROM devices d JOIN push_tokens t ON t.device_id = d.device_id WHERE t.id = %s"
                " AND t.invalid_at IS NULL AND d.revoked_at IS NULL", (t["token_id"],)).fetchone())

    @staticmethod
    def erased(conn, message_id: str) -> bool:
        """这条消息（主动消息，或一轮的回答「对话/轮」）进了拒收名单：彻底删了。"""
        return bool(conn.execute(
            "SELECT 1 FROM tombstones WHERE ext_id = %s AND ((source_id = %s AND kind = %s) OR (source_id = %s AND kind = %s))",
            (message_id, SOURCE, PROACTIVE, GW_SOURCE, TURN)).fetchone())

    def _shown(self, message_id: str, body: str, fixed: bool) -> str | None:
        """这一次送，横幅上写哪一句；这条消息彻底删了：None，不送。定写哪一句可能要问本机模型，几秒：删没删在它后面看，这几秒里删了的也不送。"""
        shown = body if fixed else kept.banner(self.pool, self.assistant(), message_id, body)
        with self.pool.connection() as conn:
            return None if self.erased(conn, message_id) else shown

    def _record(self, apns_id: str, t: dict, k: int, message_id: str, title: str, body: str,
                status: int | None, reason: str | None) -> None:
        """记回执。拿着收件的锁查这条消息删了没有：删除命令也拿这把锁，查完到写进去之间删不进来。"""
        payload = {"device_id": t["device_id"], "env": t["env"], "k": k, "status": status, "reason": reason}
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            if self.erased(conn, message_id):
                payload["erased"] = True
            else:
                payload.update(message_id=message_id, alert_title=title, alert_body=body)
            ledger.append(conn, self.blobs, SERVER, [ledger.record(PUSH_SENT, apns_id, payload, ledger.now_ms())],
                          self.max_bytes)

    def _kill(self, t: dict, reason: str) -> None:
        with self.pool.connection() as conn:
            conn.execute("UPDATE push_tokens SET invalid_at = now(), reason = %s WHERE id = %s AND invalid_at IS NULL",
                         (reason, t["token_id"]))

    async def _deliver(self, t: dict, type_: str, conversation_id: str, message_id: str, title: str, body: str,
                       ring: tuple[str, int] | None = None, fixed: bool = False, still: Callable[[], bool] | None = None) -> bool:
        env = t["env"]
        if env not in self.apns.keys:
            log.info("没配 %s 的 APNs 钥匙，不推给 %s", env, t["device_id"])
            return False
        key, t_ms = self.keys.push_key(t["push_k"]), ledger.now_ms()
        apns_id, expiration = str(uuid.uuid4()), int(time.time()) + 86400
        renew, renewed, backoff, away = False, False, self.wait_5xx, AWAY_WAIT      # renew：这一次发之前换 JWT（403 之后重试的那一次）
        waits, until = iter(RING_WAITS), ring[1] / 1000 + RING_FOR if ring else expiration
        while True:
            shown = await asyncio.to_thread(self._shown, message_id, body, fixed)      # 可能要问本机模型，几秒：还送不送（下面几样）在它后面看
            if shown is None:                                       # 排着队、等着重试的这一阵里，这条消息被彻底删了（erase.py）
                log.info("推送 %s：这条消息已经彻底删了，不再发", apns_id)
                return False
            if not await asyncio.to_thread(self._alive, t):
                log.info("推送 %s：设备或令牌已作废，不再发", apns_id)
                return False
            if ring and not await asyncio.to_thread(self.ringing, *ring):
                log.info("推送 %s：这一次提醒不用再送了", apns_id)
                return False
            if still and not await asyncio.to_thread(still):
                log.info("推送 %s：这一轮的结果不用再送了", apns_id)
                return False
            enc, ct = wire.seal_push(bytes(t["push_pub"]), key.sk, wire.push_plaintext(type_, conversation_id, message_id, title, shown, t_ms))
            payload = wire.apns_payload(key.id, enc, ct)
            if len(payload) > APNS_MAX:
                raise ValueError(f"推送载荷 {len(payload)} 字节，超过 Apple 的上限 {APNS_MAX}")
            status, reason = await self.apns.post(env, t["token"], apns_id, expiration, payload, renew=renew,
                                                  collapse=message_id if ring or still else None)
            renew = False
            await asyncio.to_thread(self._record, apns_id, t, key.id, message_id, title, shown, status, reason)
            log.info("推送 %s → %s：%s %s", apns_id, t["device_id"], status, reason or "")
            if status == 200:
                return True
            if (status, reason) in DEAD:
                await asyncio.to_thread(self._kill, t, reason)
                return False
            if (status, reason) in RENEW and not renewed:
                renew = renewed = True
                continue
            if ring and (status is None or status >= 500):
                wait = next(waits, RING_WAITS[-1])
            elif status == 429:
                wait = self.wait_429
            elif status is not None and status >= 500:
                wait, backoff = backoff, backoff * 2
            elif status is None and still:
                wait, away = away, min(away * 2, AWAY_MAX)
            else:
                return False
            if time.time() + wait > until:
                return False
            await asyncio.sleep(wait)

