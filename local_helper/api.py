"""本机档案服务。令牌仅用于桌面投递和授权回查，手机使用独立的配对入口。"""
from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass
from typing import Annotated, AsyncIterator, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import __version__, auth, authorization, capture, coverage, erase, ingest, query
from .blobstore import BlobStore, blob_key, present
from .client import storable
from .config import Settings
from .db import make_pool
from .errors import where

_SHA_RE = re.compile(r"[0-9a-f]{64}")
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
            log.error("接口出错：%s %s：%s", scope["method"], scope.get("route", "unknown"), where(e))
            if not started:
                await JSONResponse({"detail": "接口出错，参见本机服务日志"}, 500)(scope, receive, send)


@dataclass
class Caller:
    device_id: str
    platform: str

    def accepts(self, source: str) -> bool:
        return source in {"macos": ("mac:activity", "mac:manual"), "windows": ("windows:activity",)}.get(self.platform, ())


class ExchangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[str] = Field(min_length=1, max_length=2)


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
    """?kind=owner.note,owner.correction。给了却一种都没写（空的、只有逗号）：422，道理同上。"""
    if kind is None:
        return None
    if not (kinds := [x.strip() for x in kind.split(",") if x.strip()]):
        raise HTTPException(422, "kind 里一种都没写：不筛种类就不要带 kind")
    return kinds


def create_app(settings: Settings | None = None, blobs: BlobStore | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = blobs or BlobStore(settings.blob_dir)
    pool = make_pool(settings.dsn)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            pool.close()

    app = FastAPI(title="local-helper", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Quiet)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, _error: RequestValidationError):
        """不回显无效请求中的字段名、正文或查询词。"""
        return JSONResponse({"detail": "请求参数格式不正确"}, 422)

    @app.exception_handler(authorization.NotAuthorized)
    async def refused(_request: Request, e: authorization.NotAuthorized):
        return JSONResponse(e.body(), 403)

    app.state.pool, app.state.blobs, app.state.settings = pool, store, settings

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
        if scope not in scopes:
            raise HTTPException(403, f"这个令牌没有 {scope} 权限")
        return Caller(row["device_id"], row["platform"])

    def need(scope: str):
        def dep(request: Request) -> Caller:
            token = bearer(request)
            with pool.connection() as conn:
                return caller(conn, token, scope)
        return dep

    def times(t_from: str | None, t_to: str | None):
        try:
            f, t = query.parse_time(t_from), query.parse_time(t_to)
        except (ValueError, OSError, OverflowError):
            raise HTTPException(422, "时间格式不对：用 ISO 格式，或者毫秒、秒时间戳") from None
        if f and t and f >= t:
            raise HTTPException(422, "from 要早于 to：现在倒着，或者一样，这样什么都查不到")
        return f, t

    @contextmanager
    def reading(request: Request):
        """先锁总账再验令牌。提交前复核有时限的授权，避免把已经失效的结果交出去。"""
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (ingest.LEDGER_LOCK,))
            c = caller(conn, bearer(request), "read", lock=True)
            rules = authorization.as_reader(conn, c.device_id)
            yield conn, rules, c.device_id
            # 共享锁挡住撤权和删除，但不能阻止时间向前。只复核本次设备可读的来源。
            ended = authorization.load(conn)
            if any(rules.refusal(s, authorization.ACCESS, c.device_id) is None and
                   ended.refusal(s, authorization.ACCESS, c.device_id)
                   for s in authorization.known(conn)):
                raise HTTPException(403, "查询期间查看授权到期，请重新查询")

    @app.get("/healthz")
    def healthz():
        with pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"ok": True, "version": __version__}

    @app.post("/v1/exchange")
    def exchange(request: Request, body: ExchangeIn):
        """桌面开始观察前确认可否投递。写入者拿不到档案数量、活动时间或旧书签。"""
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (ingest.LEDGER_LOCK,))
            c = caller(conn, bearer(request), "write", lock=True)
            if not all(c.accepts(s) for s in body.sources):
                raise HTTPException(403, "这个平台不能送这些来源")
            refusals = authorization.load(conn).storing(body.sources)
            return {"sources": dict.fromkeys(body.sources), "denied": [asdict(r) for r in refusals]}

    def _append(c: Caller, token: str, sha: str, raw: bytes) -> dict:
        def admit(source, kind):
            if not c.accepts(source):
                return "这个平台不能送这个来源"
            return None

        with pool.connection() as conn:
            def recheck():
                if caller(conn, token, "write", lock=True) != c:
                    raise HTTPException(403, "设备变了，重新提交")
            return ingest.append_batch(conn, store, c.device_id, sha, raw, settings.max_batch_bytes,
                                       admit=admit, recheck=recheck, header=True)

    @app.put("/v1/batches/sha256:{sha}")
    async def put_batch(sha: str, request: Request, c: Caller = Depends(need("write"))):
        if not _SHA_RE.fullmatch(sha):
            raise HTTPException(422, "指纹必须是 64 位小写十六进制")
        raw = await read_body(request.stream(), settings.max_batch_bytes)
        actual = ingest.sha256_hex(raw)
        if actual != sha:
            return JSONResponse(status_code=422, content={
                "error": "hash_mismatch", "expected": sha, "actual": actual})
        try:
            return await run_in_threadpool(_append, c, bearer(request), sha, raw)
        except ingest.MissingBlobs as e:
            return JSONResponse(status_code=409, content={"error": "missing_blobs", "missing": e.missing})
        except ingest.BookmarkChanged as e:
            return JSONResponse(status_code=409, content={"error": e.error, "sources": e.sources})
        except ingest.BatchError as e:
            return JSONResponse(status_code=422, content={"error": "bad_batch", "detail": str(e), "bad": e.bad})

    @app.get("/v1/status")
    def get_status(request: Request):
        with reading(request) as (conn, _, _device):
            return query.status(conn, settings.stale_hours)

    @app.get("/v1/coverage")
    def get_coverage(request: Request, kinds: list[str] | None = Depends(_kinds), source: Given = None,
                     t_from: str | None = Query(None, alias="from"),
                     t_to: str | None = Query(None, alias="to")):
        f, t = times(t_from, t_to)
        if storable(asked := [source, *(kinds or ())]) != asked:
            raise HTTPException(422, "筛选条件包含不可用字符")
        with pool.connection() as conn:
            device = caller(conn, bearer(request), "read").device_id
            since = erase.ledger_top(conn)
            rules = authorization.as_reader(conn, device)
            allowed = {p for p in capture.PAIRS if not rules.refusal(p[0], authorization.ACCESS, device)}
            pairs = set(coverage.known(conn)) | allowed
            if source is not None and source not in {s for s, _ in pairs}:
                raise HTTPException(422, "没有这个来源，或者不许这台设备看")
            selected = [(s, k) for s, k in sorted(pairs) if (source is None or source == s) and (kinds is None or k in kinds)]
            told = coverage.report(conn, selected, rules, f, t, source)
            # 汇总可能比较慢。先让撤权和删除生效，交付前在同一连接上加锁复查。
            conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (ingest.LEDGER_LOCK,))
            caller(conn, bearer(request), "read", lock=True)
            ended = coverage.withheld(conn, told, authorization.load(conn), device, since)
            if ended == "erased":
                raise HTTPException(409, "查询期间发生删除，请重新查询")
            if ended:
                raise HTTPException(403, "查询期间访问授权发生变化，请重新查询")
            return told

    @app.get("/v1/records")
    def get_records(request: Request, kinds: list[str] | None = Depends(_kinds), source: Given = None,
                    t_from: str | None = Query(None, alias="from"),
                    t_to: str | None = Query(None, alias="to"), ext_id: Given = None, q: Given = None,
                    limit: int = Query(100, ge=1, le=1000), order: Order = "desc",
                    offset: int = Query(0, ge=0, le=2**63 - 1)):
        f, t = times(t_from, t_to)
        if storable(asked := [source, q, ext_id, *(kinds or ())]) != asked:
            raise HTTPException(422, "筛选条件包含不可用字符")
        with reading(request) as (conn, _, _device):
            return {"records": query.list_records(conn, kinds=kinds, source=source, t_from=f, t_to=t,
                                                  ext_id=ext_id, q=q, limit=limit, newest_first=order == "desc", offset=offset)}

    @app.get("/v1/records/{seq}")
    def get_record(request: Request, seq: int):
        with reading(request) as (conn, _, _device):
            rec = query.get_record(conn, seq) if 0 < seq < 2**63 else None
            if not rec:
                raise HTTPException(404, "没有这条记录")
            return rec

    @app.get("/v1/blobs/sha256:{sha}")
    def get_blob(request: Request, sha: str):
        with reading(request) as (conn, _, _device):
            row = present(conn, store, [sha]).get(sha) if _SHA_RE.fullmatch(sha) and query.may_download(conn, sha) else None
            if not row:
                raise HTTPException(404, "没有这个文件")

        def content():
            for part in store.iter_bytes(blob_key(sha)):
                # 下载过程中撤权、删除、吊销即停。网络慢时不占着总账锁和数据库连接。
                with reading(request) as (conn, _, _device):
                    if not query.may_download(conn, sha):
                        return
                yield part
        return StreamingResponse(content(), media_type="application/octet-stream",
                                 headers={"content-length": str(row["byte_size"]), "content-disposition": "attachment",
                                          "cache-control": "no-store", "x-content-type-options": "nosniff"})

    return app
