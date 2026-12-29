"""HTTP 接口。

写（采集端用，需要 write 权限）：
  POST /v1/pair                     用配对码换令牌（秘书 App 的码带 chat 权限，只能在 8091 的入口上用，这里拒收）
  POST /v1/exchange                 对表：每个来源服务器已经收到哪儿了。没被允许采集、保留，或者不许这台设备看的来源：不给，
                                    sources 里是 null，为什么写在 denied 里；存着的书签不动，也不收这台设备送来的。
                                    if_cursors 是给看的那几个的书签现在是哪一版：有这一项，就是会按条件换书签（批次头 2）
  POST /v1/blobs/held               问：这些指纹的文件你是不是已经有了
  PUT  /v1/blobs/sha256:<指纹>      上传一个文件（服务器重算指纹，对不上拒收）。请求头 Local-Helper-Source 写它是哪个来源的
                                    来源没被允许采集、保留（authorization.py）：文件和批次都回 403 not_authorized，什么都不存
  PUT  /v1/batches/sha256:<指纹>    上传一批记录（同一批重发：什么都不改，回答和第一次一样）。有一条不对的整批不收，回 422，
                                    bad 里写第几行、为什么。带着条件（if_cursors）、书签却换过了的也整批不收，回 409 bookmark_changed；
                                    没带条件、要换的书签只能带着条件换（那条流写着 conditional）的，回 409 bookmark_protected。
                                    来源 secretary、mac:gateway 和 chat.*、gateway.turn、push.sent 不收：
                                    只有本机的入口和秘书网关能写（ingest.LOCAL_SOURCES）
读（秘书用，需要 read 权限）：
  GET  /v1/status                   每个来源新到什么时候、各个存储追到哪儿了
  GET  /v1/coverage                 每个来源、种类：采集器说读过哪一段、还缺哪一段，存着几条，检索追到哪儿了；可以只问一段时间。没人说过的是 null，不是没有（coverage.py）
  GET  /v1/search                   检索
  GET  /v1/records  /v1/records/{seq}   时间线 / 单条记录
  GET  /v1/segments                 屏幕片段：从几点到几点、哪个 App 和窗口、哪些帧、看图描述
  GET  /v1/summaries                每小时、每天的总结
  GET  /v1/frames/{seq}/image       一帧屏幕的图：老帧给它自带的 JPEG，新帧从它所在的 MP4 段里取
  GET  /v1/blobs/sha256:<指纹>      取回原始文件
  GET  /v1/series   /v1/series/{名字}   时间序列；到 limit 截断了的，truncated 是 true
  GET  /v1/events                   结构化事件
  GET  /v1/memory/facts  /v1/memory/habits   秘书记住的事：关于你（可以带 q 只要含这些词的；values=1 连每条里的名字和类型一起给，./do 的关卡用）、你的习惯；在用的，真名；
                                    读以前先读回两个文件（memory.sync，不填 values）
秘书网关（只在本机用，见 docs/秘书网关.md）：
  POST /v1/gateway/ask              问一句（需要 chat 权限：会把换了代号的问题和资料发给云端）：一行一个 JSON 事件，
                                    边生成边传回（gateway.py）；事件和 docs/秘书接口.md 第 3.3 节的 stage、delta、done、error
                                    一样，只是没有入口加的 n。同一个对话一次只答一句，后来的排队。用记忆以前先读回两个文件。
                                    App 的对话（8091 的入口管轮次）回 409
  GET  /v1/gateway/turns            留底（需要 read 权限）：每一轮发给云端的全文、代号对照、回答、用时

启动（launchd/local-helper.api.plist）：uvicorn --factory local_helper.api:create_app --host 127.0.0.1 --port 8090
独立工具入口：local_helper.api:create_tools_app。只注册 /v1/tools，不加载推理或接管聊天轮次。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, AsyncIterator, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import __version__, auth, authorization, coverage, erase, ingest, query, video
from .blobstore import BlobStore, HashMismatch, blob_key, keep, present
from .client import storable
from .config import Settings
from .db import make_pool
from .errors import where
from .projections import Ctx, errand, summary
from .projections.screen import MESSAGE, SEGMENT
from .projections.search import BUCKET_DOCS
from .projections.summary import HOUR
from .secretary import CONVERSATION, SOURCE as SECRETARY, ledger, memory
from .textview import text_of

if TYPE_CHECKING:
    from .embedder import Embedder

_SHA_RE = re.compile(r"[0-9a-f]{64}")
CONVERSATION_ID = r"^[A-Za-z0-9_-]{1,64}$"
_UNSET = object()
GONE = ("文件库里没有这个文件：没传过；或者登记着、文件没了（再传一遍就补上，一共少了几个看 status 里 erase_rules 的 files_check）；"
        "或者是删除刚编出来的 MP4，一般一分钟以内放进去")
log = logging.getLogger("local_helper.api")


def _no_query(r: logging.LogRecord) -> bool:
    """uvicorn 的访问日志不写查询串：里面是检索用的词，彻底删除管不到日志。"""
    client, method, path, *rest = r.args
    r.args = (client, method, path.split("?")[0], *rest)
    return True


logging.getLogger("uvicorn.access").addFilter(_no_query)


class Quiet:
    """没人接的出错在这里接住：日志里只写类型和行号，回 500；已经开始传的断开。再往外抛，uvicorn 会把异常的内容整段写进日志。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def out(msg) -> None:
            nonlocal started
            started = True
            await send(msg)
        try:
            await self.app(scope, receive, out)
        except Exception as e:  # noqa: BLE001
            log.error("接口出错：%s %s：%s", scope["method"], scope["path"], where(e))
            if not started:
                await JSONResponse({"detail": "接口出错，原因在 data/logs/api.log"}, 500)(scope, receive, send)


@dataclass
class Caller:
    device_id: str
    scopes: set[str]


class PairIn(BaseModel):
    code: str
    name: str = Field(default="device", max_length=200)
    platform: str = Field(default="unknown", max_length=50)


class PairCodeIn(BaseModel):
    scopes: list[str] = ["write"]
    ttl_minutes: int = Field(default=15, ge=1, le=1440)


class ExchangeIn(BaseModel):
    sources: list[str] = []


class HeldIn(BaseModel):
    sha256: list[str]


class AskIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    conversation: str | None = Field(default=None, pattern=CONVERSATION_ID)   # 不给：开一个新对话


async def read_body(chunks: AsyncIterator[bytes], limit: int) -> bytes:
    """读正文，边收边数：超过 limit 个字节马上 413，不等收完。"""
    parts, size = [], 0
    async for chunk in chunks:
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, "这批太大，请拆小")
        parts.append(chunk)
    return b"".join(parts)


Order = Literal["asc", "desc"]
Given = Annotated[str | None, Query(min_length=1)]      # 筛的条件：给了就不能是空的。空的当成没有条件，会把全部都给出去


def _kinds(kind: str | None = None) -> list[str] | None:
    """?kind=note,email。给了却一种都没写（空的、只有逗号）：422，道理同上。"""
    if kind is None:
        return None
    if not (kinds := [x.strip() for x in kind.split(",") if x.strip()]):
        raise HTTPException(422, "kind 里一种都没写：不筛种类就不要带 kind")
    return kinds


def close_interrupted(pool: ConnectionPool, store: BlobStore, max_bytes: int) -> None:
    """启动时：上次经这里问、发给了云端没等到回答就断了的轮次（停在 sent），补写一版 failed，error 写 interrupted。
    App 的对话（总账里有 chat.conversation）不管：它们由 8091 的入口补写，这会儿可能正在答。"""
    from . import gateway

    with pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        for r in conn.execute(gateway._turns_sql(True) + " AND r.payload->>'status' = 'sent' AND NOT EXISTS (SELECT 1 FROM records c"
                              " WHERE c.source_id = %s AND c.kind = %s AND c.ext_id = r.payload->>'conversation')",
                              (gateway.SOURCE, gateway.TURN, gateway.DEVICE, SECRETARY, CONVERSATION)).fetchall():
            p = r["payload"] | {"status": "failed", "error": "interrupted", "error_code": "interrupted", "cloud_called": ledger.cloud_called(r["payload"])}
            ledger.append(conn, store, gateway.DEVICE, [ledger.record(
                gateway.TURN, f"{p['conversation']}/{p['turn']}", p, ledger.ms(r["t_event"]), source=gateway.SOURCE)], max_bytes)
            log.warning("接口重启前没答完：%s 第 %d 轮，补写了 interrupted", p["conversation"], p["turn"])


def create_tools_app(settings: Settings | None = None, blobs: BlobStore | None = None, *, accounts=None) -> FastAPI:
    """Standalone tool host. Only the full API owns interrupted chat recovery."""
    settings = settings or Settings.from_env()
    return _host(settings, blobs or BlobStore(settings.blob_dir), accounts, recover_chat=False)


def _host(settings: Settings, store: BlobStore, accounts, *, recover_chat: bool) -> FastAPI:
    from .local_tools import LocalData
    from .tool_api import install

    pool = make_pool(settings.dsn)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            if recover_chat:
                try:
                    await run_in_threadpool(close_interrupted, pool, store, settings.max_batch_bytes)
                except Exception as e:  # noqa: BLE001
                    log.error("接口起不来：%s", where(e))
                    raise RuntimeError("接口起不来，原因在上一行") from None
            yield
        finally:
            pool.close()

    app = FastAPI(title="local-helper", version=__version__, lifespan=lifespan)
    app.add_middleware(Quiet)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, e: RequestValidationError):
        """哪一处不对、为什么；不带回原文：里面有落单的代理项时写不出来。"""
        return JSONResponse({"detail": [{k: x[k] for k in ("type", "loc", "msg")} for x in e.errors()]}, 422)

    @app.exception_handler(authorization.NotAuthorized)
    async def refused(_request: Request, e: authorization.NotAuthorized):
        return JSONResponse(e.body(), 403)

    app.state.pool, app.state.blobs, app.state.settings = pool, store, settings
    install(app, LocalData(pool, settings, store, accounts=accounts))
    return app


def create_app(settings: Settings | None = None, embedder: Embedder | None | object = _UNSET,
               blobs: BlobStore | None = None, *, accounts=None) -> FastAPI:
    from . import gateway
    from .cloud import make_cloud
    from .embedder import make_embedder
    from .projections.registry import REGISTRY
    from .vision import make_vision

    settings = settings or Settings.from_env()
    store = blobs or BlobStore(settings.blob_dir)
    emb: Embedder | None = make_embedder(settings) if embedder is _UNSET else embedder  # type: ignore[assignment]
    ctx = Ctx(blobs=store, embedder=emb, vision=make_vision(settings), diary=Path(settings.diary_dir), sends_out=settings.sends_out)
    app = _host(settings, store, accounts, recover_chat=True)
    pool = app.state.pool
    app.state.ctx = ctx
    app.state.cloud = make_cloud(settings)       # 秘书网关用的云端模型；没配 key 是 None

    def bearer(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            raise HTTPException(401, "缺少令牌")
        return header[7:].strip()

    def caller(conn, token: str, scope: str, *, lock: bool = False) -> Caller:
        row = auth.lookup_token(conn, token, lock=lock)
        if not row:
            raise HTTPException(401, "令牌无效或已作废")
        scopes = set(row["scopes"])
        if not scopes.intersection({"read", "write", "admin", "chat"}):
            raise HTTPException(403, "仅限受托工具")
        if scope != "any" and scope not in scopes and "admin" not in scopes:
            raise HTTPException(403, f"这个令牌没有 {scope} 权限")
        return Caller(row["device_id"], scopes)

    def need(scope: str):
        def dep(request: Request) -> Caller:
            token = bearer(request)
            with pool.connection() as conn:
                return caller(conn, token, scope)
        return dep

    def times(t_from: str | None, t_to: str | None):
        try:
            f, t = query.parse_time(t_from), query.parse_time(t_to)
        except ValueError:
            raise HTTPException(422, "时间格式不对：用 ISO 格式，或者毫秒、秒时间戳") from None
        if f and t and f >= t:
            raise HTTPException(422, "from 要早于 to：现在倒着，或者一样，这样什么都查不到")
        return f, t

    def known(conn, **asked):
        """筛的种类、来源没收到过的：422（query.unknown）。"""
        if what := query.unknown(conn, **asked):
            raise HTTPException(422, what)

    # ───────────── 基础 ─────────────

    @app.get("/healthz")
    def healthz():
        with pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"ok": True, "version": __version__}

    @app.post("/v1/pair")
    def pair(body: PairIn):
        with pool.connection() as conn:
            if conn.execute("SELECT 1 FROM pair_codes WHERE code_sha256 = %s AND 'chat' = ANY(scopes)",
                            (ingest.sha256_hex(body.code.strip().encode()),)).fetchone():
                raise HTTPException(403, "这是秘书 App 的配对码，只能在 8091 的入口上用（local-helper secretary pair）")
            out = auth.redeem_pair_code(conn, body.code, body.name, body.platform)
        if not out:
            raise HTTPException(403, "配对码不对、已过期或已用过")
        return out

    @app.post("/v1/admin/pair-codes")
    def new_pair_code(body: PairCodeIn, _c: Caller = Depends(need("admin"))):
        try:
            with pool.connection() as conn:
                code, expires = auth.create_pair_code(conn, body.scopes, body.ttl_minutes)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return {"code": code, "expires_at": expires}

    # ───────────── 写 ─────────────

    @app.post("/v1/exchange")
    def exchange(body: ExchangeIn, c: Caller = Depends(need("write"))):
        """null 有两种：denied 里有它，是不给看（收没收到过都这么答）；没有它，是从没收到过。采集端靠 denied 分清，不当成从头开始。"""
        with pool.connection() as conn:
            rules = authorization.load(conn)
            refusals = rules.storing(body.sources) + rules.closed(body.sources, c.device_id)
            told = sorted(set(body.sources) - {r.source for r in refusals})
            rows = {r["source_id"]: r for r in conn.execute(
                "SELECT source_id, cursor, last_received, last_event, record_count FROM sources"
                " WHERE source_id = ANY(%s)", (told,))}
        kept = {s: r["cursor"] for s, r in rows.items()}
        return {
            "server_time_ms": int(datetime.now(timezone.utc).timestamp() * 1000),
            "sources": {s: ({k: v for k, v in rows[s].items() if k != "source_id"} if s in rows else None)
                        for s in body.sources},
            "denied": [asdict(r) for r in refusals],
            "if_cursors": {s: ingest.bookmark_version(kept, s) for s in told},
        }

    @app.post("/v1/blobs/held")
    def held(body: HeldIn, _c: Caller = Depends(need("write"))):
        wanted = [s for s in body.sha256 if _SHA_RE.fullmatch(s)]
        with pool.connection() as conn:
            have = present(conn, store, wanted)
        return {"held": sorted(have), "missing": sorted(set(body.sha256) - have.keys())}

    def _blob(sha: str) -> dict | None:
        with pool.connection() as conn:
            return present(conn, store, [sha]).get(sha)

    def _storing(source: str) -> None:
        with pool.connection() as conn:
            if refusals := authorization.load(conn).storing([source]):
                raise authorization.NotAuthorized(refusals)

    def _keep(sha: str, path: str, size: int, mime: str | None, actual: str, source: str) -> None:
        with pool.connection() as conn:
            keep(conn, store, sha, path, size, mime, actual, source)

    @app.put("/v1/blobs/sha256:{sha}")
    async def put_blob(sha: str, request: Request, source: Annotated[str, Header(alias="Local-Helper-Source")], _c: Caller = Depends(need("write"))):
        if not _SHA_RE.fullmatch(sha):
            raise HTTPException(422, "指纹必须是 64 位小写十六进制")
        await run_in_threadpool(_storing, source)            # 没被允许的，一个字节都不写进临时文件
        if await run_in_threadpool(_blob, sha):
            async for _ in request.stream():
                pass
            return {"status": "exists"}

        digest, size = hashlib.sha256(), 0
        fd, tmp = tempfile.mkstemp(dir=store.tmp_dir())
        try:
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > settings.max_blob_bytes:
                        raise HTTPException(413, "文件太大")
                    digest.update(chunk)
                    f.write(chunk)
            await run_in_threadpool(need("write"), request)      # 正文可以传很久：收完再查一次令牌
        except BaseException:
            os.unlink(tmp)
            raise
        try:                 # 没登记成（别的错）：临时文件留着，后台活照它把放进去的那一份也删掉（blobstore.keep）
            await run_in_threadpool(_keep, sha, tmp, size, request.headers.get("content-type"), digest.hexdigest(), source)
        except authorization.NotAuthorized:
            os.unlink(tmp)
            raise
        except HashMismatch as e:
            os.unlink(tmp)
            return JSONResponse(status_code=422, content={"error": "hash_mismatch", "expected": e.expected,
                                                          "actual": e.actual})
        Path(tmp).unlink(missing_ok=True)
        return JSONResponse(status_code=201, content={"status": "stored", "size": size})

    def _append(device_id: str, sha: str, raw: bytes) -> dict:
        with pool.connection() as conn:
            return ingest.append_batch(conn, store, device_id, sha, raw, settings.max_batch_bytes)

    @app.put("/v1/batches/sha256:{sha}")
    async def put_batch(sha: str, request: Request, c: Caller = Depends(need("write"))):
        if not _SHA_RE.fullmatch(sha):
            raise HTTPException(422, "指纹必须是 64 位小写十六进制")
        raw = await read_body(request.stream(), settings.max_batch_bytes)
        actual = ingest.sha256_hex(raw)
        if actual != sha:
            return JSONResponse(status_code=422, content={
                "error": "hash_mismatch", "expected": sha, "actual": actual})
        await run_in_threadpool(need("write"), request)
        try:
            return await run_in_threadpool(_append, c.device_id, sha, raw)
        except ingest.MissingBlobs as e:
            return JSONResponse(status_code=409, content={"error": "missing_blobs", "missing": e.missing})
        except ingest.BookmarkChanged as e:
            return JSONResponse(status_code=409, content={"error": e.error, "sources": e.sources})
        except ingest.BatchError as e:
            return JSONResponse(status_code=422, content={"error": "bad_batch", "detail": str(e), "bad": e.bad})

    # ───────────── 读 ─────────────
    # 每个读接口先 as_reader：这一次事务里只看得到这台设备获准看的来源，条数、新鲜度也是（authorization.py）

    @app.get("/v1/status")
    def get_status(c: Caller = Depends(need("any"))):
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            return query.status(conn, settings.stale_hours, REGISTRY, ctx)

    @app.get("/v1/coverage")
    def get_coverage(request: Request, kinds: list[str] | None = Depends(_kinds), source: Given = None,
                     t_from: str | None = Query(None, alias="from"),
                     t_to: str | None = Query(None, alias="to"),
                     c: Caller = Depends(need("read"))):
        f, t = times(t_from, t_to)
        if storable(asked := [source, *(kinds or ())]) != asked:      # 去掉存不下的字再查，答的就是另一个名字的
            raise HTTPException(422, "source、kind 里有存不下的字：空字符或落单的代理项")
        with pool.connection() as conn:
            since = erase.ledger_top(conn)
            rules = authorization.as_reader(conn, c.device_id)
            # 不许这台设备看的和从没收到过的，回答一样。不列有哪些可用：列的时候准看的，送到时可能已经不准了
            if source is not None and not conn.execute("SELECT 1 FROM sources WHERE source_id = %s", (source,)).fetchone():
                raise HTTPException(422, "没有这个来源（source），或者不许这台设备看")
            told = coverage.report(conn, [(s, k) for s, k in coverage.known(conn)
                                          if (source is None or s == source) and (kinds is None or k in kinds)], rules, f, t, source)
            # 给出去以前：令牌、授权、删除都照现在的再核对一次，不说是哪一个来源。核对完到事务结束谁也插不进来：撤权、删除要拿收件的锁，
            # 吊销要改设备和令牌那两行。先拿收件的锁，再锁那两行（先后见 ingest.LEDGER_LOCK）：等收件的锁的时候不挡着吊销
            conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (ingest.LEDGER_LOCK,))
            caller(conn, bearer(request), "read", lock=True)      # 就用这个连接：拿着一个再等一个，连接池会互相等死
            ended = coverage.withheld(conn, told, authorization.load(conn), c.device_id, since)
            if ended == "erased":
                raise HTTPException(409, "读的时候删过东西：这一份不给，重新问")
            if ended:
                raise HTTPException(403, "读的时候，里面有来源不再许这台设备看了：这一份不给，重新问")
            return told

    @app.get("/v1/search")
    def get_search(q: str, kinds: list[str] | None = Depends(_kinds), source: Given = None,
                   t_from: str | None = Query(None, alias="from"),
                   t_to: str | None = Query(None, alias="to"),
                   limit: int = Query(20, ge=1, le=200), mode: str = "auto", expand: bool = True,
                   c: Caller = Depends(need("read"))):
        if mode not in ("auto", "keyword", "vector"):
            raise HTTPException(422, "mode 只能是 auto、keyword、vector")
        f, t = times(t_from, t_to)
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            known(conn, kinds=kinds, source=source, made=(*BUCKET_DOCS, MESSAGE, errand.DOC))
            late = query.unread(conn, "search")         # 找以前先数：数完才收进来的，多算一条不要紧，不会漏说
            return {**query.search(conn, ctx.embedder, q, kinds=kinds, source=source, t_from=f, t_to=t,
                                   limit=limit, mode=mode, expand=expand), "keyword": late}

    @app.get("/v1/records")
    def get_records(kinds: list[str] | None = Depends(_kinds), source: Given = None,
                    t_from: str | None = Query(None, alias="from"),
                    t_to: str | None = Query(None, alias="to"),
                    limit: int = Query(100, ge=1, le=1000), order: Order = "desc",
                    c: Caller = Depends(need("read"))):
        f, t = times(t_from, t_to)
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            known(conn, kinds=kinds, source=source)
            recs = query.list_records(conn, kinds=kinds, source=source, t_from=f,
                                      t_to=t, limit=limit, newest_first=order == "desc")
            return {"records": recs,
                    "freshness": query.freshness_for(conn, found={r["source"] for r in recs},
                                                     source=source, kinds=kinds)}

    @app.get("/v1/segments")
    def get_segments(source: Given = None,
                     t_from: str | None = Query(None, alias="from"),
                     t_to: str | None = Query(None, alias="to"),
                     limit: int = Query(100, ge=1, le=1000), order: Order = "desc",
                     c: Caller = Depends(need("read"))):
        f, t = times(t_from, t_to)
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            known(conn, source=source)
            late = query.unread(conn, "screen_segments")
            segs = query.list_segments(conn, source=source, t_from=f, t_to=t, limit=limit,
                                       newest_first=order == "desc")
            return {"segments": segs, **late,
                    "freshness": query.freshness_for(conn, found={s["source"] for s in segs},
                                                     source=source, kinds=[SEGMENT])}

    @app.get("/v1/summaries")
    def get_summaries(level: str | None = None, source: Given = None,
                      t_from: str | None = Query(None, alias="from"),
                      t_to: str | None = Query(None, alias="to"),
                      limit: int = Query(100, ge=1, le=1000), order: Order = "desc",
                      c: Caller = Depends(need("read"))):
        if level not in (None, "hour", "day"):
            raise HTTPException(422, "level 只能是 hour、day")
        f, t = times(t_from, t_to)
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            known(conn, source=source)
            late = query.unread(conn, "screen_segments", "screen_summaries")         # 总结是照片段写的
            waiting = summary.unwritten(conn, level, source, f, t)                     # 先数：数完才写出来的，多算一个不要紧，不会漏说
            sums = query.list_summaries(conn, level=level, source=source, t_from=f, t_to=t, limit=limit,
                                        newest_first=order == "desc")
            return {"summaries": sums, **late, "unwritten": waiting,
                    "freshness": query.freshness_for(conn, found={s["source"] for s in sums},
                                                     source=source, kinds=[HOUR])}

    @app.get("/v1/records/{seq}")
    def get_record(seq: int, c: Caller = Depends(need("read"))):
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            rec = query.get_record(conn, seq)
        if not rec:
            raise HTTPException(404, "没有这条记录")
        if rec["kind"] == "email" and any(b["role"] == "original" for b in rec["blobs"]):      # 邮件的字都在原文里，payload 只有邮箱名
            rec["text"] = "\n".join(text_of(rec, ctx.get_blob))
        return rec

    @app.get("/v1/frames/{seq}/image")
    def get_frame_image(seq: int, c: Caller = Depends(need("read"))):
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            where = query.frame_image(conn, seq)
            if where is not None and "video" in where:     # 删除刚编出来的新 MP4 还没放进文件库：读原文件（video.read）
                try:
                    mp4 = video.read(conn, store, where["video"]["sha256"])
                except FileNotFoundError:
                    raise HTTPException(404, GONE) from None
        if where is None:
            raise HTTPException(404, "没有这一帧屏幕记录")
        if "erased" in where:
            raise HTTPException(404, f"这一帧的图已经删了（删除记录 {where['erased']}，见 docs/删除.md）")
        if "blob" in where:
            return _send(where["blob"]["sha256"], c.device_id)
        if "video" in where:
            return Response(video.frame_jpeg(mp4, where["video"]["offset_index"]), media_type="image/jpeg")
        raise HTTPException(404, "这一帧还没有图：Screenpipe 把截图放满 10 分钟才压进 MP4 段，搬运器随后上传；"
                                 "或者截图被 Screenpipe 扣下了（设了不录的窗口）")

    def _send(sha: str, device_id: str) -> StreamingResponse:
        """一个文件原样给出去；文件库里没有、用它的来源都不许这台设备看：404。"""
        with pool.connection() as conn:
            authorization.as_reader(conn, device_id)
            row = present(conn, store, [sha]).get(sha) if _SHA_RE.fullmatch(sha) else None
        if not row:
            raise HTTPException(404, GONE)
        return StreamingResponse(store.iter_bytes(blob_key(sha)),
                                 media_type=row["mime"] or "application/octet-stream",
                                 headers={"content-length": str(row["byte_size"])})

    @app.get("/v1/blobs/sha256:{sha}")
    def get_blob(sha: str, c: Caller = Depends(need("read"))):
        return _send(sha, c.device_id)

    @app.get("/v1/series")
    def get_series_list(c: Caller = Depends(need("read"))):
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            late = query.unread(conn, "timeseries")
            return {"series": query.list_series(conn), **late, "freshness": query.freshness_for(conn)}

    @app.get("/v1/series/{series}")
    def get_series(series: str, key: str | None = None,
                   t_from: str | None = Query(None, alias="from"),
                   t_to: str | None = Query(None, alias="to"),
                   bucket: str | None = None, agg: str = "avg", tz_offset_min: int = 0,
                   limit: int = Query(10000, ge=1, le=200000),
                   c: Caller = Depends(need("read"))):
        f, t = times(t_from, t_to)
        try:
            with pool.connection() as conn:
                authorization.as_reader(conn, c.device_id)
                late = query.unread(conn, "timeseries")
                out = query.query_series(conn, series, key=key, t_from=f, t_to=t, bucket=bucket,
                                         agg=agg, tz_offset_min=tz_offset_min, limit=limit)
                out.update(late, freshness=query.freshness_for(conn, kinds=query.series_kinds(series)))
                return out
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/v1/events")
    def get_events(type: Given = None, id: Given = None,
                   t_from: str | None = Query(None, alias="from"),
                   t_to: str | None = Query(None, alias="to"),
                   limit: int = Query(50, ge=1, le=500), c: Caller = Depends(need("read"))):
        f, t = times(t_from, t_to)
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            late, has = query.unread(conn, "events_calendar", "events_jsonld"), query.event_types(conn)
            if type and type not in has and not late["behind"]:          # 还没整理完的，说不准有没有这一种
                raise HTTPException(422, f"没有 {type} 这一种（type），有的是：{'、'.join(has) or '还什么都没有'}")
            evs = query.list_events(conn, type_=type, identifier=id, t_from=f, t_to=t, limit=limit)
            return {"events": evs, **late,
                    "undated": query.undated_events(conn, type_=type, identifier=id, t_from=f, t_to=t) if f or t else 0,
                    "freshness": query.freshness_for(conn, found={e["source"] for e in evs})}

    # ───────────── 秘书网关 ─────────────

    locks: dict[str, threading.Lock] = {}       # 每个对话一把锁：同一个对话一次只答一句，轮次和代号不会撞
    locks_guard = threading.Lock()

    @app.post("/v1/gateway/ask")
    def gateway_ask(body: AskIn, c: Caller = Depends(need("chat"))):
        if storable(body.text) != body.text:
            raise HTTPException(422, "text 里有存不下的字：空字符或落单的代理项")
        conversation = body.conversation or gateway.new_conversation()
        with pool.connection() as conn:
            if conn.execute("SELECT 1 FROM chat_conversations WHERE conversation_id = %s", (conversation,)).fetchone():
                raise HTTPException(409, "这是秘书 App 的对话，轮次由 8091 的入口定：在 App 里接着问")
        try:
            gw = gateway.Gateway(pool, ctx, app.state.cloud, settings, c.device_id)
        except gateway.NotConfigured as e:
            raise HTTPException(503, str(e)) from None
        with locks_guard:
            lock = locks.setdefault(conversation, threading.Lock())

        def lines():
            turn = None                    # 还没定下是第几轮就出错的：没有这一轮，总账里也没有
            with lock:
                try:
                    read_back()
                    with pool.connection() as conn:
                        turn = gateway.next_turn(conn, conversation)
                    for ev in gw.ask(conversation, turn, body.text):
                        yield json.dumps(ev, ensure_ascii=False) + "\n"
                except Exception as e:  # noqa: BLE001 —— 已经开始传了，状态码改不了：最后一行说出了什么错
                    log.error("秘书网关：对话 %s 第 %s 轮出错：%s", conversation, turn, where(e))
                    yield json.dumps({"type": "error", "error": gateway.error_code(e), "detail": gateway.error_text(e),
                                      "conversation": conversation, "turn": turn}, ensure_ascii=False) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson")

    def read_back() -> None:
        """用记忆以前读回两个文件（和入口同一个函数、同一把锁，memory.sync）：你刚在 Obsidian 里改的马上用上。只读回，不填 values。"""
        memory.sync(memory.Files(pool, ctx.blobs, settings.max_batch_bytes, Path(settings.about_me), Path(settings.habits)))

    @app.get("/v1/memory/facts")
    def get_facts(q: str | None = None, values: bool = False, c: Caller = Depends(need("read"))):
        read_back()
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            facts = memory.find_facts(conn, q)
            return {"facts": [x | ({"values": e["values"]} if values else {}) for x, e in zip(memory.local_objs(conn, facts), facts)],
                    "freshness": query.freshness(conn, [SECRETARY])}

    @app.get("/v1/memory/habits")
    def get_habits(c: Caller = Depends(need("read"))):
        read_back()
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            return {"habits": memory.local_objs(conn, memory.habits(conn)),
                    "freshness": query.freshness(conn, [SECRETARY])}

    @app.get("/v1/gateway/turns")
    def gateway_turns(conversation: str | None = Query(None, pattern=CONVERSATION_ID),
                      t_from: str | None = Query(None, alias="from"),
                      t_to: str | None = Query(None, alias="to"),
                      limit: int = Query(20, ge=1, le=500), order: Order = "desc",
                      c: Caller = Depends(need("read"))):
        f, t = times(t_from, t_to)
        with pool.connection() as conn:
            authorization.as_reader(conn, c.device_id)
            return {"turns": gateway.list_turns(conn, conversation=conversation, t_from=f, t_to=t, limit=limit,
                                                newest_first=order == "desc"),
                    "freshness": query.freshness(conn, [gateway.SOURCE])}

    return app
