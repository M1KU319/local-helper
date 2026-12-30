"""采集入口的传输层：配对、外层检查、防重放、吊销、按平台收什么、分块传录音、在 Mac 上删没删、钥匙、命令。

真的加密层、真的参考客户端、真的入口（直接调 ASGI，不开端口）、真的文件库目录；数据库是假的（Db）：只认这几个模块会发的语句，
别的一律报错。所以这里不证明 SQL 本身对、事务和锁对、版本和删除对：那要连真的测试库。收件的总账是一个列表（Box.append），
逐行检查、每一条的样子、编号和总账合不合是真的（ingest.parse_batch、capture）。授权的规矩也是真的（authorization.Rules）：
开头只准采集和保留，没写过谁能看。钥匙目录的 tmutil 是假的。数据全是编的。
不用 conftest：pytest --noconftest tests/test_inbox_transport.py"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

import local_helper
from local_helper import auth, authorization, capture, ingest
from local_helper.blobstore import BlobStore, blob_key
from local_helper.config import Settings
from local_helper.secretary import cli, keys, pairing, uploads, wire
from paired_client import ApiError, Client, OuterError
from local_helper.secretary.server import ACCEPTS, SEEN, WINDOW, WRONG_CODES, Entrance

ROOT = Path(__file__).resolve().parent.parent
VECTORS = Path(__file__).parent / "vectors"
UPLOAD = json.loads((VECTORS / "upload-python.json").read_text())
AAC = base64.b64decode(UPLOAD["file"]["base64"])
SHA = hashlib.sha256(AAC).hexdigest()
T = 1_796_810_400_000
NOTE = "0b3c5d7e-1f20-4a31-8b42-9c53ad64be75"
OTHER = "1b3c5d7e-1f20-4a31-8b42-9c53ad64be75"
THIRD, FOURTH = f"2{OTHER[1:]}", f"3{OTHER[1:]}"


def adts(size: int, first: int = 0xF9) -> bytes:
    """编的 ADTS：头对，里面是零。first：FF 后面那个字节，Apple 的写法是 F9。最后一帧可能断在半截，像录到一半被杀。"""
    n = 200
    return ((bytes([0xFF, first, 0x50, 0x40 | n >> 11, n >> 3 & 0xFF, (n & 7) << 5 | 0x1F, 0xFC]) + bytes(n - 7)) * (size // n + 1))[:size]


# ───────────── 假的数据库 ─────────────

class Rows(list):
    def __init__(self, rows=(), rowcount=None):
        super().__init__(rows)
        self.rowcount = len(self) if rowcount is None else rowcount

    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class Db:
    """既是连接池，也是连接。每条语句照开头认（RULES），不认识的报错：换了语句，这里要跟着换。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.codes, self.devices, self.seen, self.blobs, self.uploads, self.uploaded = {}, {}, {}, {}, {}, {}
        self.records: list[dict] = []          # 总账：先到的在前。blobs 是 [(指纹, 类型)]，last 是最后一次说是什么时候
        self.tombstones: set[tuple] = set()    # 按编号删掉的（来源, 种类, 编号）
        self.contents: list[str] = []          # executemany 算出来、还没取走的
        self.ran: list[str] = []               # 执行过的语句，按先后

    @contextmanager
    def connection(self):
        yield self

    @contextmanager
    def transaction(self):
        yield self

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, sql, params=()):
        for head, fn in self.RULES:
            if sql.startswith(head):
                with self.lock:
                    self.ran.append(sql)
                    out = fn(self, *params)
                return out if isinstance(out, Rows) else Rows(out or [])
        raise AssertionError(f"假的数据库不认识：{sql}")

    def executemany(self, sql, rows, returning):
        assert sql.startswith("SELECT record_content(") and returning
        self.contents = [self._content(p.obj, gone, start, end, tz, blobs.obj) for p, gone, start, end, tz, blobs in rows]

    def fetchone(self):
        return {"content": self.contents[0]}

    def nextset(self):
        self.contents.pop(0)

    # 配对码、设备、防重放

    def _usable(self, scope):
        return [c for c in self.codes.values() if not c["used"] and c["expires"] > datetime.now(timezone.utc) and scope in c["scopes"]]

    def _new_code(self, sha, scopes, expires):
        self.codes[sha] = {"sha": sha, "scopes": scopes, "expires": expires, "used": False}

    def _burn(self, scope):
        for c in self._usable(scope):
            c["expires"] = datetime.now(timezone.utc)

    def _device(self, did):
        d = self.devices.get(did)
        return [d] if d and not d["revoked_at"] and d["sign_pub"] else []

    def _new_device(self, did, name, platform, sign_pub, app, osv):
        now = datetime.now(timezone.utc)
        self.devices[did] = {"device_id": did, "name": name, "platform": platform, "sign_pub": sign_pub, "created_at": now, "last_seen_at": now,
                             "app_version": app, "os_version": osv, "revoked_at": None}

    def _saw(self, sha, at):
        if sha in self.seen:
            return Rows(rowcount=0)
        self.seen[sha] = at
        return Rows(rowcount=1)

    def _forget(self, before):
        self.seen = {k: v for k, v in self.seen.items() if v >= before}

    # 传文件

    def _drop_part(self, did, sha):
        return Rows(rowcount=int(self.uploads.pop((did, sha), None) is not None))

    def _new_part(self, did, sha, size, mime):
        self.uploads.setdefault((did, sha), {"size": size, "mime": mime, "received": 0, "at": datetime.now(timezone.utc)})

    def _got(self, n, did, sha):
        self.uploads[did, sha]["received"] = n

    def _gc_parts(self, closed, keep):
        old = datetime.now(timezone.utc) - keep
        gone = [k for k, u in self.uploads.items() if closed or u["at"] < old or self.devices[k[0]]["revoked_at"]]
        for k in gone:
            del self.uploads[k]
        return [{"device_id": d, "sha256": s} for d, s in gone]

    def _uses(self, sha, did=None):
        return any(s == sha for r in self.records if did in (None, r["device_id"]) for s, _ in r["blobs"])

    def _in_use(self, keep):
        self.uploaded = {s: d for s, d in self.uploaded.items() if s in self.blobs and not self._uses(s, d)}

    def _gc_unused(self):
        gone = [s for s, d in self.uploaded.items() if self.devices[d]["revoked_at"]]
        for s in gone:
            del self.uploaded[s]
        return [{"sha256": s, "used": self._uses(s)} for s in gone]

    def _own(self, shas, mime, did, source, kind, did2):
        assert did == did2
        return [{"sha256": s} for s in shas if s in self.blobs and self.blobs[s]["mime"] == mime and (self.uploaded.get(s) == did or any(
            (s, mime) in r["blobs"] and (r["source_id"], r["kind"], r["device_id"], r["erased_by"]) == (source, kind, did, None) for r in self.records))]

    @staticmethod
    def _content(*said) -> str:
        return hashlib.sha256(ingest.canonical([str(x) if isinstance(x, datetime) else x for x in said])).hexdigest()

    def _voices(self, source, kind, ids):
        return [r for r in self.records if (r["source_id"], r["kind"]) == (source, kind) and r["ext_id"] in ids]

    def _known(self, *ids):
        ids = set(zip(*ids))
        return [{**r, "erased": r["erased_by"] is not None, "banned": (r["source_id"], r["kind"], r["ext_id"]) in self.tombstones}
                for r in self.records if (r["source_id"], r["kind"], r["ext_id"]) in ids]

    def _erased(self, source, kind, ids):
        rows = self._voices(source, kind, ids)
        return [{"ext_id": x} for x in {r["ext_id"] for r in rows if r["erased_by"]} - {r["ext_id"] for r in rows if not r["erased_by"] and not r["gone"]}]

    def put(self, device_id, r) -> bool:
        """总账里加一条，r 是 ingest.parse_batch 读出来的。和它现在的那一版一样的不加，返回 False。"""
        content = self._content(r["payload"], r["gone"], r["t_event"], r["t_event_end"], r["tz_offset_min"], r["blobs"])
        for row in self.records:
            if (row["source_id"], row["kind"], row["ext_id"], row["content_sha256"], row["erased_by"]) == (*ingest.identity(r), content, None):
                row["last"] = max(row["last"], r["t_captured"])
                return False
        self.records.append({"source_id": r["source"], "kind": r["kind"], "ext_id": r["ext_id"], "device_id": device_id, "t_event": r["t_event"],
                             "t_event_end": r["t_event_end"], "tz_offset_min": r["tz_offset_min"], "t_captured": r["t_captured"], "last": r["t_captured"],
                             "gone": r["gone"], "content_sha256": content, "erased_by": None, "payload": r["payload"],
                             "blobs": [(b["sha256"], b["mime"]) for b in r["blobs"]]})
        return True

    def erase(self, ext_id, source="iphone:voice", kind="voice.memo"):
        """本人在 Mac 上彻底删了：各版内容清空，编号以后拒收，没有别的记录在用的文件也没了。"""
        for r in self._voices(source, kind, [ext_id]):
            shas = [s for s, _ in r["blobs"]]
            r.update(erased_by=7, gone=True, payload={}, blobs=[], content_sha256="x")
            for sha in shas:
                if not self._uses(sha):
                    self.blobs.pop(sha, None)
        self.tombstones.add((source, kind, ext_id))

    RULES = [
        ("INSERT INTO pair_codes", _new_code),
        ("SELECT 1 FROM pair_codes WHERE used_at", lambda db, scope: [{"?column?": 1}] * bool(db._usable(scope))),
        ("SELECT 1 FROM pair_codes WHERE code_sha256", lambda db, h, scope: [{"?column?": 1}] * any(c["sha"] == h for c in db._usable(scope))),
        ("UPDATE pair_codes SET used_at", lambda db, h: db.codes[h].update(used=True)),
        ("UPDATE pair_codes SET expires_at", _burn),
        ("SELECT platform, sign_pub FROM devices", _device),
        ("SELECT device_id, name, platform, created_at", lambda db: list(db.devices.values())),
        ("INSERT INTO devices (device_id, name, platform, sign_pub, last_seen_at, app_version, os_version)", _new_device),
        ("UPDATE devices SET last_seen_at", lambda db, did: None),
        ("UPDATE devices SET app_version", lambda db, app, osv, did: db.devices[did].update(app_version=app, os_version=osv)),
        ("DELETE FROM seen_requests", _forget),
        ("INSERT INTO seen_requests", _saw),
        ("NOTIFY local_helper_secretary", lambda db: None),
        ("SELECT pg_advisory_xact_lock", lambda db, n: None),
        ("SELECT sha256, byte_size, mime FROM blobs", lambda db, shas: [db.blobs[s] for s in shas if s in db.blobs]),
        ("INSERT INTO blobs", lambda db, sha, size, mime: db.blobs.update({sha: {"sha256": sha, "byte_size": size, "mime": mime}})),
        ("DELETE FROM uploads WHERE device_id", _drop_part),
        ("DELETE FROM uploads u USING devices", _gc_parts),
        ("INSERT INTO uploads", _new_part),
        ("SELECT size, mime, received FROM uploads", lambda db, did, sha: [dict(db.uploads[did, sha])]),
        ("SELECT sha256, received FROM uploads", lambda db, did, shas: [{"sha256": s, **u} for (d, s), u in db.uploads.items()
                                                                       if d == did and s in shas and u["received"]]),
        ("SELECT device_id, sha256 FROM uploads", lambda db: [{"device_id": d, "sha256": s} for d, s in db.uploads]),
        ("UPDATE uploads SET received", _got),
        ("INSERT INTO uploaded", lambda db, sha, did: db.uploaded.update({sha: did})),
        ("DELETE FROM uploaded u WHERE u.stored_at", _in_use),
        ("DELETE FROM uploaded u USING devices", _gc_unused),
        ("SELECT b.sha256 FROM blobs b WHERE b.sha256 = ANY(%s) AND b.mime = %s AND (EXISTS (SELECT 1 FROM uploaded", _own),
        ("SELECT mime FROM blobs", lambda db, sha: [db.blobs[sha]] if sha in db.blobs else []),
        ("SELECT 1 FROM devices WHERE device_id = %s AND revoked_at IS NULL FOR SHARE", _device),
        ("SELECT ext_id, device_id, t_event, gone, erased_by FROM records", _voices),
        ("SELECT ext_id FROM tombstones", lambda db, source, kind, ids: [{"ext_id": x} for x in ids if (source, kind, x) in db.tombstones]),
        ("SELECT r.source_id, r.kind, r.ext_id, r.device_id, r.t_event,", _known),
        ("SELECT ext_id FROM records WHERE source_id = %s AND kind = %s AND ext_id = ANY(%s) GROUP BY", _erased),
    ]


# ───────────── 入口，不开端口 ─────────────

class Held:
    """一个请求：头到了，正文留着最后 10 个字节；finish() 才发完，返回外层状态码。"""

    def __init__(self, box: "Box", raw: bytes, headers: dict):
        self.box, self.go, reading, first = box, asyncio.Event(), threading.Event(), [True]

        async def receive():
            if first:
                first.clear()
                reading.set()
                return {"type": "http.request", "body": raw[:-10], "more_body": True}
            await self.go.wait()
            return {"type": "http.request", "body": raw[-10:], "more_body": False}
        self.answer = asyncio.run_coroutine_threadsafe(box.asgi(headers, receive), box.loop)
        assert reading.wait(5)                     # 查过设备、验过签名，正在等正文

    def finish(self) -> int:
        self.box.loop.call_soon_threadsafe(self.go.set)
        return self.answer.result(5)[0]


class Box(httpx.BaseTransport):
    def __init__(self, tmp: Path, monkeypatch):
        monkeypatch.setattr(keys, "subprocess", SimpleNamespace(run=lambda *a, **k: SimpleNamespace(stdout="[Excluded] ")))
        (tmp / "archive").mkdir()
        self.settings = Settings(dsn="postgresql://nobody@db.invalid/none", blob_dir=str(tmp / "archive"), secretary_dir=str(tmp / "secretary"),
                                 pair_socket=str(tmp / "pair.sock"), secretary_url="https://inbox.invalid/lh")
        self.shift, self.batches, self.died, self.receipts = 0.0, [], [], {}
        self.decisions = {("*", a, authorization.HERE): ("allow", None) for a in ("collect", "retain")}
        self.db, self.store = Db(), BlobStore(self.settings.blob_dir)
        self.app = Entrance(self.settings, blobs=self.store, clock=lambda: time.time() + self.shift, die=lambda: self.died.append(1))
        self.app.keys.rotate()
        self.app.pool = self.app.quick_pool = self.db
        monkeypatch.setattr(authorization, "load", self.rules)
        monkeypatch.setattr(ingest, "append_batch", self.append)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()
        self.app.quick.shutdown()

    def rules(self, _conn) -> authorization.Rules:
        self.db.ran.append("授权")
        return authorization.Rules(datetime.now(timezone.utc), dict(self.decisions))

    def deny(self, source: str, activity: str = "collect", party: str = authorization.HERE) -> None:
        self.decisions[source, activity, party] = ("deny", None)

    def show(self, source: str, party: str = authorization.ANY, effect: str = "allow", expires: datetime | None = None) -> None:
        """准不准这台设备看这个来源。"""
        self.decisions[source, "access", party] = (effect, expires)

    def revoke(self, c: Client) -> None:
        self.db.devices[c.device_id]["revoked_at"] = datetime.now(timezone.utc)

    def append(self, conn, blobs, device_id, sha, raw, max_bytes, *, header):
        """收件换成假的，先后照 ingest.append_batch：读每一行、设备和授权、同一批再来、编号和总账合不合、拒收删掉的、文件在不在、存。
        读、授权的规矩、合不合都是真的，存进一个列表；版本先后、按时间窗补删没有。"""
        assert sha == hashlib.sha256(raw).hexdigest()
        records = ingest.parse_batch(raw, max_bytes, None, header).records
        if not records:
            raise ingest.BatchError("空批次")
        if self.db.devices[device_id]["revoked_at"]:
            raise authorization.NotAuthorized([authorization.Refusal(r["source"], "collect", device_id, "revoked") for r in records])
        if refusals := authorization.load(conn).storing({r["source"] for r in records}):
            raise authorization.NotAuthorized(refusals)
        if sha in self.receipts:
            owner, out = self.receipts[sha]
            if owner != device_id:
                raise ingest.BatchError("批次不能跨设备重用")
            return {"status": "duplicate", **out}
        try:
            capture.check_batch(conn, device_id, [json.loads(r["raw"]) for r in records])
        except capture.Refused as e:
            raise ingest.BatchError(str(e), [{"line": records[i]["line"], "error": why} for i, why in e.bad]) from None
        kept = [r for r in records if ingest.identity(r) not in self.db.tombstones]
        if missing := {b["sha256"] for r in kept for b in r["blobs"]} - self.db.blobs.keys():
            raise ingest.MissingBlobs(sorted(missing))
        self.batches.append((device_id, records))
        new = sum(self.db.put(device_id, r) for r in kept)
        self.receipts[sha] = device_id, (out := {"records": len(records), "new": new, "same": len(kept) - new, "refused": len(records) - len(kept)})
        return {"status": "stored", **out}

    async def asgi(self, headers, receive, method="POST", path="/lh") -> tuple[int, bytes]:
        sent = []

        async def send(msg):
            sent.append(msg)
        pairs = headers.items() if isinstance(headers, dict) else headers
        await self.app({"type": "http", "method": method, "path": path,
                        "headers": [(k.lower().encode(), v.encode()) for k, v in pairs]}, receive, send)
        assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]
        return sent[0]["status"], sent[1]["body"]

    def post(self, raw: bytes, headers, **kw) -> tuple[int, bytes]:
        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}
        return asyncio.run_coroutine_threadsafe(self.asgi(headers, receive, **kw), self.loop).result(10)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        status, body = self.post(request.read(), dict(request.headers))
        return httpx.Response(status, content=body)

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(5)

    def invite(self) -> str:
        return pairing.invite(self.db, self.settings, self.app.keys)

    def client(self, platform="ios", *, pair=True) -> Client:
        c = Client.from_invite(self.invite(), platform=platform, http=httpx.Client(transport=self))
        if pair:
            c.pair(f"测试 {platform}")
        return c


@pytest.fixture()
def box(tmp_path, monkeypatch):
    b = Box(tmp_path, monkeypatch)
    yield b
    b.stop()


def record(source: str, kind: str, ext_id: str = NOTE, **more) -> dict:
    return {"source": source, "kind": kind, "ext_id": ext_id, "t_event_ms": T, "t_captured_ms": T + 1000, "tz_offset_min": 0, "payload": {}, **more}


def visit(**more) -> dict:
    return record("iphone:location", "location.visit", str(T),
                  payload={"lat": 51.5, "lon": -0.12, "accuracy_m": 20.0, "arrival_ms": T}, **more)


def memo(ext_id: str = NOTE, sha: str = SHA) -> dict:
    return record("iphone:voice", "voice.memo", ext_id, t_event_end_ms=T + 400, payload={"duration_s": 0.4, "stop": "user"},
                  blobs=[{"sha256": sha, "role": "original", "mime": "audio/aac", "name": f"{ext_id}.aac"}])


def marker(ext_id: str = NOTE, **more) -> dict:
    """手机上删了的标记，App 就是这么写的（Collector.addGone）。"""
    r = {"source": "iphone:voice", "kind": "voice.memo", "ext_id": ext_id, "t_event_ms": T, "t_captured_ms": T + 5000, "gone": True, "payload": {}}
    return {k: v for k, v in {**r, **more}.items() if v is not None}


def note(source: str, ext_id: str = NOTE, **more) -> dict:
    return record(source, "owner.note", ext_id, payload={"text": "编的：钥匙放在抽屉里", **more})


def correction(source: str, ext_id: str = OTHER, target: str = NOTE) -> dict:
    return record(source, "owner.correction", ext_id, payload={"text": "编的：钥匙在门口", "target": target})


def fails(status: int, error: str, fn, *args, **kw) -> dict:
    with pytest.raises(ApiError) as e:
        fn(*args, **kw)
    assert (e.value.status, e.value.body["error"]) == (status, error)
    return e.value.body


# ───────────── 这几个模块带进来什么 ─────────────

def test_the_entrance_loads_no_model_chat_or_projection_code():
    code = "import sys, local_helper.secretary.server, local_helper.secretary.cli\nprint(*sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"},
                         check=True, capture_output=True, text=True).stdout.split()
    loaded = {m.removeprefix("local_helper.") for m in out if m.startswith("local_helper.")}
    assert {m for m in loaded if m.startswith("secretary.")} == {f"secretary.{m}" for m in ("cli", "keys", "pairing", "server", "uploads", "wire")}
    assert not {m.split(".")[0] for m in loaded} & {"gateway", "projections", "inference", "embedder", "vision", "cloud", "runtime", "transcribe",
                                                   "agent", "agent_tools", "models", "query", "client", "contracts"}


# ───────────── 字节格式：和两边存着的向量对得上 ─────────────

def test_the_python_vectors_still_reproduce():
    v, h = json.loads((VECTORS / "lh1-python.json").read_text()), bytes.fromhex
    req, res = v["request"], v["response"]
    gw = wire.p256_private(h(v["gateway"]["private_key"]))
    body, _, _ = wire.seal_request(wire.p256_public(gw), 1, [h(req["plaintext"])], eks=h(req["ephemeral_private_key"]))
    assert body == h(req["body"]) and wire.pad_envelope(json.loads(req["envelope"])) == h(req["plaintext"])
    created, keyid = re.search(r'created=(\d+);keyid="([^"]+)"', req["headers"]["signature-input"]).groups()
    headers = wire.signed_headers(body, wire.p256_private(h(v["device"]["sign_private_key"])), keyid, int(created), deterministic=True)
    assert {k: headers[k] for k in req["headers"]} == req["headers"]
    _, ctx, enc = wire.open_request(body, wire.hpke_private(wire.KEM_P256, h(v["gateway"]["private_key"])))
    sealer = wire.ResponseSealer(ctx, enc, nonce=h(res["response_nonce"]))
    assert (sealer.secret, sealer.key, sealer.aead_nonce) == (h(res["export_secret"]), h(res["aead_key"]), h(res["aead_nonce"]))
    assert sealer.nonce_bytes + b"".join(sealer.chunk(h(c)) for c in res["chunks"] if c) + sealer.final() == h(res["body"])


def test_requests_sealed_and_signed_by_the_swift_app_open():
    h = bytes.fromhex
    gw = json.loads((VECTORS / "lh1-python.json").read_text())["gateway"]
    v = json.loads((VECTORS / "lh1-swift.json").read_text())
    for req in v["requests"]:
        plain, ctx, _ = wire.open_request(h(req["body"]), wire.hpke_private(wire.KEM_P256, h(gw["private_key"])))
        assert plain == h(req["plaintext"]) and json.loads(plain) == json.loads(req["envelope"])
        assert ctx.export(wire.RES_LABEL, 32) == h(req["export_secret"])
        hd = req["headers"]
        assert wire.content_digest(h(req["body"])) == hd["content-digest"]
        assert wire.signature_base(hd["content-digest"], hd["signature-input"]) == req["signature_base"]
        wire.verify(h(v["device"]["sign_public_key"]), req["signature_base"], wire.unb64(wire.SIG_RE.fullmatch(hd["signature"])[1]))


# ───────────── 配对、hello ─────────────

def test_pairing_the_way_the_installed_iphone_does_it(box):
    inv = json.loads(box.invite())
    # 装着的 App 读这一行时每一项都要有，push_keys 要是数组
    assert set(inv) == {"lh_pair", "url", "local", "code", "ohttp_keys", "push_keys", "exp_ms"}
    assert inv["lh_pair"] == 1 and inv["push_keys"] == [] and inv["url"] == "https://inbox.invalid/lh"
    c = Client(inv["local"], wire.unb64(inv["ohttp_keys"]), http=httpx.Client(transport=box))
    body = {"code": inv["code"], "name": "iPhone", "platform": "ios", "sign_pub": wire.b64(wire.p256_public(c.sign_key)),
            "push_pub": wire.b64(wire.p256_public(ec.generate_private_key(ec.SECP256R1()))), "app_version": "1.0 (1)", "os_version": "iOS 27.1"}
    status, out = c.exchange("POST", "/v1/pair", body, keyid="pair")
    assert status == 201 and set(out) == {"device_id", "server_time_ms", "protocol"} and out["protocol"] == 1
    assert "push" not in str(box.db.devices[out["device_id"]])                  # 推送公钥不存
    c.device_id = out["device_id"]
    hello = c.hello(app_version="1.1 (2)")
    assert set(hello) == {"device_id", "protocols", "server_version", "server_time_ms", "ohttp_keys"} and hello["protocols"] == [1]
    assert box.db.devices[c.device_id]["app_version"] == "1.1 (2)"
    # 码只能用一次
    with pytest.raises(OuterError) as e:
        c.exchange("POST", "/v1/pair", body, keyid="pair")
    assert e.value.status == 401


@pytest.mark.parametrize("change", [{"platform": "windows"}, {"platform": ["ios"]}, {"sign_pub": "AAAA"}, {"name": ""}, {"name": "a\0"}, {"app_version": None}, {"unexpected": "private"}])
def test_a_malformed_pairing_uses_up_nothing(box, change):
    c = box.client(pair=False)
    good = {"code": c.code, "name": "x", "platform": "ios", "sign_pub": wire.b64(wire.p256_public(c.sign_key)), "app_version": "1", "os_version": "1"}
    fails(400, "bad_request", c.call, "POST", "/v1/pair", {**good, **change}, keyid="pair")
    assert c.call("POST", "/v1/pair", good, keyid="pair")["device_id"] in box.db.devices


def test_the_outer_signature_has_to_match_the_key_being_paired(box):
    c = box.client(pair=False)
    other = wire.b64(wire.p256_public(ec.generate_private_key(ec.SECP256R1())))
    fails(400, "bad_request", c.call, "POST", "/v1/pair", {"code": c.code, "name": "x", "platform": "ios", "sign_pub": other,
                                                           "app_version": "1", "os_version": "1"}, keyid="pair")
    assert not box.db.devices and c.pair("x")


def test_wrong_codes_burn_every_unused_one(box):
    c = box.client(pair=False)
    right, c.code = c.code, "0000-0000-0000"
    for _ in range(WRONG_CODES):
        fails(403, "bad_code", c.pair, "x")
    c.code = right
    with pytest.raises(OuterError) as e:
        c.pair("x")
    assert e.value.status == 401 and not box.db.devices


def test_a_code_made_for_a_token_does_not_pair_an_app(box):
    code, _ = auth.create_pair_code(box.db, ["write"], 15)
    c = Client("http://unused.invalid/lh", box.app.keys.ohttp_keys(), http=httpx.Client(transport=box))
    c.code = code
    with pytest.raises(OuterError) as e:
        c.pair("x")
    assert e.value.status == 401


# ───────────── 外层检查、防重放、吊销 ─────────────

def outer(got: tuple[int, bytes]) -> tuple[int, str | None]:
    status, body = got
    return status, json.loads(body)["type"].rsplit("#", 1)[1] if body else None


def test_outer_checks(box):
    c = box.client()

    def sealed(**kw):
        raw, headers, _, _ = c.seal("POST", "/v1/hello", {"app_version": "1", "os_version": "1"}, **kw)
        return raw, headers
    raw, hd = sealed()
    assert outer(box.post(raw, hd, path="/v1/batches")) == (404, None)
    assert outer(box.post(raw, hd, method="GET")) == (404, None)
    assert outer(box.post(raw, {**hd, "content-type": "application/json"})) == (415, None)
    assert outer(box.post(raw, {**hd, "content-length": str(wire.MAX_BODY + 1)})) == (413, None)
    assert outer(box.post(b"x" * (wire.MAX_BODY + 1), hd)) == (413, None)
    for name in ("content-digest", "signature-input", "signature"):
        assert outer(box.post(raw, {k: v for k, v in hd.items() if k != name})) == (401, None)
        assert outer(box.post(raw, [*hd.items(), (name, hd[name])])) == (401, None)            # 重复
    assert outer(box.post(raw[:-1] + bytes([raw[-1] ^ 1]), hd)) == (401, None)                 # 摘要对不上
    assert outer(box.post(*sealed(keyid="dev_0000000000000000"))) == (401, None)               # 不认识的设备
    for off in (-WINDOW - 5, WINDOW + 5):
        assert outer(box.post(*sealed(created=c.created() + off))) == (400, "date")
    good, c.sign_key = c.sign_key, ec.generate_private_key(ec.SECP256R1())
    assert outer(box.post(*sealed())) == (401, None)                                           # 别的钥匙签的
    c.sign_key = good
    short = raw[:-1024]
    assert outer(box.post(short, wire.signed_headers(short, good, c.device_id, c.created()))) == (400, None)
    odd = bytes([9]) + raw[1:]
    assert outer(box.post(odd, wire.signed_headers(odd, good, c.device_id, c.created()))) == (400, "ohttp-key")
    # 签名对、密文被换过：解不开
    bad = raw[:-1] + bytes([raw[-1] ^ 1])
    assert outer(box.post(bad, wire.signed_headers(bad, good, c.device_id, c.created()))) == (400, None)
    assert box.post(*sealed())[0] == 200


def test_a_replay_is_refused_for_as_long_as_it_could_pass_the_clock(box):
    c = box.client()
    raw, headers, _, _ = c.seal("POST", "/v1/batches", {"records": [visit()]}, created=int(time.time()) + WINDOW - 1)
    assert box.post(raw, headers)[0] == 200
    assert outer(box.post(raw, headers)) == (401, None)
    box.shift = 2 * WINDOW - 3                                # 还在时间窗里
    assert outer(box.post(raw, headers)) == (401, None)
    box.shift = SEEN + 5
    assert outer(box.post(raw, headers)) == (400, "date")
    assert len(box.batches) == 1


def test_a_body_held_back_past_the_window_is_refused(box):
    c = box.client()
    raw, headers, _, _ = c.seal("POST", "/v1/batches", {"records": [visit()]})
    held, seen = Held(box, raw, headers), dict(box.db.seen)
    box.shift = WINDOW + 1
    assert held.finish() == 408 and not box.batches and box.db.seen == seen        # 晚了的不进防重放表


def test_a_replay_that_waits_for_the_database_past_the_window_is_refused(box, monkeypatch):
    """记着上一次的那一行刚过期删了：插得进去，也不收。"""
    c, admit = box.client(), box.app._admit
    raw, headers, _, _ = c.seal("POST", "/v1/batches", {"records": [visit()]})
    assert box.post(raw, headers)[0] == 200

    def slow(*args):
        box.shift = WINDOW + 1
        box.db.seen.clear()
        return admit(*args)
    monkeypatch.setattr(box.app, "_admit", slow)
    assert box.post(raw, headers)[0] == 408 and len(box.batches) == 1


def test_a_device_revoked_while_its_body_is_coming_stores_nothing(box):
    c = box.client()
    raw, headers, _, _ = c.seal("POST", "/v1/batches", {"records": [visit()]})
    held = Held(box, raw, headers)
    box.db.devices[c.device_id]["revoked_at"] = datetime.now(timezone.utc)
    assert held.finish() == 401 and not box.batches
    assert outer(box.post(*c.seal("POST", "/v1/hello", {})[:2])) == (401, None)


@pytest.mark.parametrize("ask, module, name", [
    (lambda c: c.upload([visit()]), ingest, "append_batch"), (lambda c: c.upload([{**visit(), "x": 1}]), capture, "validate"),
    (lambda c: c.memos([NOTE]), uploads, "erased"), (lambda c: c.held([SHA]), uploads, "held")])
def test_a_device_revoked_while_its_answer_is_made_does_not_get_it(box, monkeypatch, ask, module, name):
    """办成了、办不成的回答都不给它；不等命令行的通知。"""
    c, other, real = box.client(), box.client(), getattr(module, name)

    def slow(*args, **kw):
        box.revoke(c)
        return real(*args, **kw)
    monkeypatch.setattr(module, name, slow)
    with pytest.raises(OuterError) as e:
        ask(c)
    assert e.value.status == 401 and not box.batches
    monkeypatch.setattr(module, name, real)
    assert other.upload([visit()])["records"] == 1            # 别的设备照常


def test_no_answer_when_the_device_cannot_be_checked_again(box, monkeypatch):
    c, known, asked = box.client(), box.app._known, []

    def once(keyid):
        asked.append(keyid)
        if len(asked) > 1:
            raise RuntimeError("编的：数据库断了")
        return known(keyid)
    monkeypatch.setattr(box.app, "_known", once)
    with pytest.raises(OuterError) as e:
        c.upload([visit()])
    assert e.value.status == 503


def test_the_revocation_notice_cleans_up_at_once(box, monkeypatch):
    cleaned = threading.Event()
    monkeypatch.setattr(uploads, "gc", lambda pool, store: cleaned.set())
    box.loop.call_soon_threadsafe(box.app.notified, "revoke")
    assert cleaned.wait(5)


def test_no_database_means_no_entrance(tmp_path):
    """数据库连不上：告诉 uvicorn 起不来，不生成钥匙，也不听套接字。"""
    s, sent = Settings(dsn=f"postgresql:///none?host={tmp_path}/none", secretary_dir=str(tmp_path / "secretary"), pair_socket=str(tmp_path / "pair.sock")), []

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(msg):
        sent.append(msg["type"])
    asyncio.run(Entrance(s)({"type": "lifespan"}, receive, send))
    assert sent == ["lifespan.startup.failed"] and not list(tmp_path.iterdir())


# ───────────── 只剩这几个接口 ─────────────

@pytest.mark.parametrize("method, path", [
    ("GET", "/v1/sync"), ("POST", "/v1/messages"), ("PUT", "/v1/push-token"), ("GET", "/v1/decisions"), ("GET", "/v1/memory"), ("POST", "/v1/memory"),
    ("GET", "/v1/consent"), ("PUT", "/v1/consent/health"), ("PATCH", "/v1/reminders/x"), ("PATCH", f"/v1/learn/{NOTE}"), ("PATCH", f"/v1/corrections/{NOTE}"),
    ("GET", f"/v1/messages/{NOTE}/banner"), ("POST", f"/v1/tool-operations/{NOTE}/result"), ("GET", f"/v1/conversations/{NOTE}/turns/1/events"),
    ("GET", "/v1/batches"), ("PUT", "/v1/blobs/sha256:ABC"), ("GET", f"/v1/blobs/sha256:{SHA}")])
def test_everything_else_is_gone(box, method, path):
    fails(404, "not_found", box.client().call, method, path)


def test_pairing_and_paired_requests_do_not_mix(box):
    c = box.client()
    box.invite()
    fails(403, "forbidden", c.call, "POST", "/v1/pair", {})
    fails(403, "forbidden", c.call, "POST", "/v1/batches", {"records": [visit()]}, keyid="pair")
    assert not box.batches


# ───────────── 送记录：按配对时的平台 ─────────────

ALL = {("iphone:location", "location.visit"), ("iphone:voice", "voice.memo"), *((s, k) for s in ("iphone:manual", "mac:manual") for k in ("owner.note", "owner.correction"))}


def test_what_each_platform_may_send():
    may = {p: {(s, k) for s, k in capture.PAIRS if s in sources} for p, sources in ACCEPTS.items()}
    assert may == {"ios": {x for x in ALL if x[0].startswith("iphone:")}, "macos": {x for x in ALL if x[0] == "mac:manual"}}


@pytest.mark.parametrize("platform", ["ios", "macos"])
def test_records_the_platform_may_send_are_taken(box, platform):
    c = box.client(platform)
    rows = [visit(), note("iphone:manual")] if platform == "ios" else [note("mac:manual")]
    assert c.upload(rows) == {"records": len(rows), "new": len(rows), "same": 0, "refused": 0}
    device, got = box.batches[0]
    assert device == c.device_id and [(r["source"], r["kind"], r["ext_id"]) for r in got] == [(r["source"], r["kind"], r["ext_id"]) for r in rows]


@pytest.mark.parametrize("platform, source, kind", [
    ("ios", "mac:manual", "owner.note"), ("ios", "mac:activity", "activity.interval"), ("ios", "iphone:health", "health.quantity"),
    ("ios", "iphone:motion", "motion.activity"), ("ios", "iphone:calendar", "calendar.event"), ("ios", "iphone:location", "location.point"),
    ("ios", "iphone:voice", "owner.note"), ("ios", "iphone:manual", "voice.memo"), ("ios", "secretary", "chat.message"), ("ios", "local-helper", "ledger.erase"),
    ("macos", "iphone:manual", "owner.note"), ("macos", "iphone:location", "location.visit"), ("macos", "iphone:voice", "voice.memo"),
    ("macos", "mac:activity", "activity.interval"), ("macos", "windows:activity", "activity.gap"), ("macos", "mac:gateway", "gateway.turn")])
def test_one_record_from_elsewhere_refuses_the_batch_and_names_the_line(box, platform, source, kind):
    good = visit() if platform == "ios" else note("mac:manual")
    body = fails(422, "bad_batch", box.client(platform).upload, [good, record(source, kind)])
    assert [b["line"] for b in body["bad"]] == [2] and not box.batches


@pytest.mark.parametrize("source", ["mac:activity", "windows:activity"])
def test_well_formed_records_of_another_collector_are_refused_too(box, source):
    """样子都对，只是不归这台设备送。"""
    active = {"source": source, "kind": "activity.interval", "ext_id": NOTE, "t_event_ms": T, "t_event_end_ms": T + 1, "payload": {"app": "a.b", "actor": "unknown"}}
    capture.validate(active)
    for platform, rows in (("ios", [active, note("mac:manual")]), ("macos", [active, note("iphone:manual"), visit(), memo(), marker()])):
        c = box.client(platform)
        said = {fails(422, "bad_batch", c.upload, [r])["detail"] for r in rows}
        assert said == {"第 1 条：这台设备不能送这个来源"}
    assert not box.batches


def test_the_platform_is_the_one_paired_not_one_claimed_later(box):
    c = box.client("macos")
    c.platform = "ios"
    fails(422, "bad_batch", c.upload, [visit()])
    fails(422, "bad_batch", c.call, "POST", "/v1/batches", {"records": [visit()], "platform": "ios"})
    box.db.devices[c.device_id]["platform"] = "server"             # 不认识的平台：什么都不收，什么都不答
    fails(422, "bad_batch", c.upload, [note("mac:manual")])
    fails(403, "forbidden", c.memos, [NOTE], "owner.note")


@pytest.mark.parametrize("platform, source", [("ios", "iphone:manual"), ("macos", "mac:manual")])
def test_notes_and_corrections_are_only_ever_added(box, platform, source):
    """更正和它指的那条可以同一批到。原样重送不算新的；同一个编号换了内容、指着别处的更正不收，总账不动。"""
    c, other = box.client(platform), box.client(platform)
    first = [note(source, ref="编的标签"), correction(source)]
    assert c.upload(first)["new"] == 2 and c.upload(first)["new"] == 2                     # 同一批再来：第一次的回答
    assert c.upload([*first, correction(source, THIRD)]) == {"records": 3, "new": 1, "same": 2, "refused": 0}
    for who, r in ((c, note(source, ref="别的")), (c, {**correction(source), "t_event_ms": T + 1}), (c, correction(source, FOURTH, OTHER)),
                   (c, correction(source, FOURTH, FOURTH)), (other, note(source, ref="编的标签")), (other, correction(source, FOURTH))):
        fails(422, "bad_batch", who.upload, [r])
    assert [r["ext_id"] for r in box.db.records] == [NOTE, OTHER, THIRD]


@pytest.mark.parametrize("change", [{"payload": {"text": " "}}, {"payload": {"text": "a" * 16_385}}, {"payload": {"text": "a", "zzz": 1}}, {"t_event_ms": T + 0.5},
                                    {"ext_id": "N-1"}, {"cursor": 1}, {"kind": "owner.correction"}])
def test_a_malformed_note_is_refused_with_a_reason_that_quotes_nothing(box, change):
    body = fails(422, "bad_batch", box.client().upload, [visit(), {**note("iphone:manual"), **change}])
    assert [b["line"] for b in body["bad"]] == [2] and "zzz" not in str(body) and "cursor" not in str(body) and not box.batches


def test_batch_refusals_keep_their_shape(box):
    c = box.client()
    assert fails(409, "missing_blobs", c.upload, [memo()])["missing"] == [SHA]
    box.deny("iphone:location")
    denied = fails(403, "not_authorized", c.upload, [visit()])["denied"]
    assert [(d["source"], d["activity"]) for d in denied] == [("iphone:location", "collect")]
    for body in ({}, {"records": {}}, {"records": [], "x": 1}):
        fails(422, "bad_batch", c.call, "POST", "/v1/batches", body)
    for header in ({}, visit()):                    # 不收批次头，混在一条好好的记录里的也不收：不然能换掉书签
        fails(422, "bad_batch", c.upload, [{**header, "local_helper_batch": 1, "cursors": {"iphone:location": {}}}])
    assert not box.batches


def test_an_unexpected_error_says_nothing_about_the_content(box, monkeypatch, caplog):
    def broken(*args, **kw):
        raise RuntimeError("编的：抽屉里的钥匙")
    monkeypatch.setattr(ingest, "append_batch", broken)
    body = fails(500, "internal", box.client().upload, [visit()])
    assert "钥匙" not in json.dumps(body, ensure_ascii=False) + caplog.text


# ───────────── 传录音 ─────────────

def stored(box) -> bool:
    return SHA in box.db.blobs and box.store.get_bytes(blob_key(SHA)) == AAC


def parts(box) -> list[str]:
    return sorted(p.name for p in Path(box.store.tmp_dir()).iterdir())


def test_the_upload_vector(box):
    """tests/vectors/upload-python.json：断在半路、重发、接着传、送记录，回答逐条一样。"""
    c = box.client()
    for step in UPLOAD["steps"]:
        got = c.exchange(step["request"]["method"], step["request"]["path"], step["request"]["body"])
        if step["response"] is not None:             # null：回答丢了
            assert got == (step["response"]["status"], step["response"]["body"]), step["note"]
    assert stored(box) and parts(box) == [] and box.db.uploaded == {}


def test_resume_from_what_the_mac_really_has(box):
    c = box.client()
    c.put_chunk(SHA, 0, len(AAC), AAC[:2000])
    part = uploads.part_path(box.store, c.device_id, SHA)
    part.write_bytes(AAC[:700])                       # 临时文件比记下的短
    assert c.held([SHA])["partial"] == {SHA: 700}
    assert fails(409, "offset_mismatch", c.put_chunk, SHA, 2000, len(AAC), AAC[2000:])["received"] == 700
    assert c.put_file(AAC, chunk=900) == SHA and stored(box) and parts(box) == []
    assert c.put_chunk(SHA, 0, len(AAC), AAC[:10]) == {"status": "exists"}


def test_a_wrong_hash_throws_the_file_away(box):
    c, bad = box.client(), AAC[:-1] + bytes([AAC[-1] ^ 1])
    body = fails(422, "hash_mismatch", c.put_chunk, SHA, 0, len(AAC), bad)
    assert body["expected"] == SHA and not box.db.blobs and not box.db.uploads and parts(box) == []
    assert c.put_file(AAC) == SHA


def test_another_device_starts_from_the_beginning(box):
    a, b = box.client(), box.client()
    a.put_chunk(SHA, 0, len(AAC), AAC[:1000])
    assert b.held([SHA])["partial"] == {}
    assert fails(409, "offset_mismatch", b.put_chunk, SHA, 1000, len(AAC), AAC[1000:])["received"] == 0


@pytest.mark.parametrize("sent, end", [(0, 900), (1000, 2000), (1000, len(AAC))])      # 第一块、中间一块、最后一块
def test_without_permission_no_chunk_is_kept(box, sent, end):
    c = box.client()
    if sent:
        c.put_chunk(SHA, 0, len(AAC), AAC[:sent])
    box.deny("iphone:voice")
    assert fails(403, "not_authorized", c.put_chunk, SHA, sent, len(AAC), AAC[sent:end])["denied"][0]["source"] == "iphone:voice"
    assert not box.db.uploads and parts(box) == [] and not box.db.blobs


@pytest.mark.parametrize("change, status, error", [
    ({"source": "iphone:health"}, 400, "bad_request"), ({"source": "iphone:voice2"}, 400, "bad_request"), ({"source": None}, 400, "bad_request"),
    ({"mime": "audio/mp4"}, 400, "bad_request"), ({"mime": None}, 400, "bad_request"), ({"extra": 1}, 400, "bad_request"),
    ({"offset": -1}, 400, "bad_request"), ({"offset": True}, 400, "bad_request"), ({"size": 0}, 400, "bad_request"), ({"data": ""}, 400, "bad_request"),
    ({"data": "****"}, 400, "bad_request"), ({"size": 2}, 400, "bad_request"), ({"size": uploads.MAX_FILE + 1}, 413, "too_large"),
    *(({"data": wire.b64(b"x" * (uploads.CHUNK + n)), "size": 1 << 20}, 413, "too_large") for n in (1, 2))])
def test_only_voice_aac_in_well_formed_chunks(box, change, status, error):
    body = {"offset": 0, "size": len(AAC), "mime": "audio/aac", "source": "iphone:voice", "data": wire.b64(AAC[:900]), **change}
    fails(status, error, box.client().call, "PUT", f"/v1/blobs/sha256:{SHA}", body)
    assert not box.db.uploads and parts(box) == []


def test_a_full_chunk_fits(box):
    data = adts(uploads.CHUNK + 1)
    sha = hashlib.sha256(data).hexdigest()
    assert box.client().put_chunk(sha, 0, len(data), data[:uploads.CHUNK]) == {"status": "partial", "received": uploads.CHUNK, "size": len(data)}


def test_old_apps_that_name_no_source_are_told_to_upgrade(box):
    """400 会让旧的 App 把录音当成坏的，不再传。"""
    fails(426, "upgrade_required", box.client().call, "PUT", f"/v1/blobs/sha256:{SHA}", {"offset": 0, "size": 1, "data": "AA=="})


def test_a_mac_does_not_upload_files(box):
    c = box.client("macos")
    fails(403, "forbidden", c.put_file, AAC)
    fails(403, "forbidden", c.put_chunk, SHA, 0, len(AAC), AAC)
    fails(403, "forbidden", c.held, [SHA])
    assert not box.db.uploads and parts(box) == []


def test_held_asks_for_plain_fingerprints(box):
    c = box.client()
    for shas in (None, "x", ["A" * 64], [1], ["0" * 64] * (uploads.MAX_HELD + 1)):
        fails(400, "bad_request", c.held, shas)


@pytest.mark.parametrize("sent, end", [(0, 900), (1000, 2000), (1000, len(AAC))])
def test_a_device_revoked_during_a_chunk_stores_none_of_it(box, monkeypatch, sent, end):
    """第 8 步查过以后才吊销的：拿着锁再查一遍，这一块不写，已经收下的一半也删掉。"""
    c, real = box.client(), uploads.chunk
    if sent:
        c.put_chunk(SHA, 0, len(AAC), AAC[:sent])

    def late(*args):
        box.revoke(c)
        return real(*args)
    monkeypatch.setattr(uploads, "chunk", late)
    with pytest.raises(OuterError) as e:
        c.put_chunk(SHA, sent, len(AAC), AAC[sent:end])
    assert e.value.status == 401 and not box.db.uploads and parts(box) == [] and not box.db.blobs and not box.db.uploaded


@pytest.mark.parametrize("sent, end, writes", [(1000, 2000, "UPDATE uploads SET received"), (1000, len(AAC), "INSERT INTO blobs")])
def test_each_chunk_checks_the_device_and_the_grant_under_the_lock(box, sent, end, writes):
    """锁的先后：uploads 的行、收件的锁、设备的行，再看授权，然后才写。"""
    c = box.client()
    c.put_chunk(SHA, 0, len(AAC), AAC[:sent])
    box.db.ran.clear()
    c.put_chunk(SHA, sent, len(AAC), AAC[sent:end])
    at = [next(i for i, q in enumerate(box.db.ran) if q.startswith(head)) for head in (
        "SELECT size, mime, received FROM uploads", "SELECT pg_advisory_xact_lock", "SELECT 1 FROM devices WHERE device_id = %s AND revoked_at IS NULL FOR SHARE",
        "授权", writes)]
    assert at == sorted(at)


@pytest.mark.parametrize("head", [b"\0\0\0\x1cftypM4A isom", b"RIFF\x24\0\0\0WAVEfmt ", b"ID3\x04\0\0\0\0\0\0", b"\xff\xfb\x90\x64" + bytes(20), bytes(20), b"\xff\xf1\x50",
                                  adts(200) + b"\0" * 20, b"\xff\xf9\x7c" + adts(200)[3:]])
def test_what_is_plainly_not_adts_is_refused_before_anything_is_stored(box, head):
    """m4a、wav、带 ID3 的、mp3、全零、不够一个头、第二帧不是帧头、采样率的编号无效。"""
    c, sha = box.client(), hashlib.sha256(head).hexdigest()
    for size in (len(head), len(head) + 5000):                  # 一块就完的；后面还有的，第一块就不收
        fails(422, "wrong_type", c.put_chunk, sha, 0, size, head)
        assert not box.db.uploads and parts(box) == [] and not box.db.blobs


@pytest.mark.parametrize("data", [adts(5000), adts(5000, 0xF1), adts(150), adts(207), adts(203)])
def test_adts_the_way_the_phone_writes_it_is_taken(box, data):
    """Apple 写的头是 FF F9，存着的向量是 FF F1；断在半截的（录到一半被杀）也收。"""
    assert box.client().put_file(data) in box.db.blobs


def test_a_half_sent_before_the_type_was_checked_is_checked_at_the_end(box):
    c, data = box.client(), b"RIFF" + bytes(2000)
    sha = hashlib.sha256(data).hexdigest()
    box.db.uploads[c.device_id, sha] = {"size": len(data), "mime": "audio/aac", "received": 1000, "at": datetime.now(timezone.utc)}
    uploads.part_path(box.store, c.device_id, sha).write_bytes(data[:1000])
    fails(422, "wrong_type", c.put_chunk, sha, 1000, len(data), data[1000:])
    assert not box.db.blobs and not box.db.uploads and parts(box) == []


# ───────────── 只看得见、只能用自己传的录音 ─────────────

def shelve(box, data: bytes, mime: str | None) -> str:
    """文件库里本来就有的一个文件。"""
    sha = hashlib.sha256(data).hexdigest()
    box.store.put_bytes(blob_key(sha), data)
    box.db.blobs[sha] = {"sha256": sha, "byte_size": len(data), "mime": mime}
    return sha


@pytest.mark.parametrize("whose", ["别的来源的旧文件", "旧文件，说是 AAC", "别的手机刚传完的", "别的手机的录音", "没有"])
def test_files_that_are_not_its_own_look_like_no_file_at_all(box, whose):
    """held、PUT、引用它的记录，三处的回答和真的没有一样。"""
    c, other = box.client(), box.client()
    if whose == "别的来源的旧文件":
        shelve(box, AAC, "message/rfc822")
    elif whose == "旧文件，说是 AAC":
        shelve(box, AAC, "audio/aac")
    elif whose != "没有":
        other.put_file(AAC)
        if whose == "别的手机的录音":
            other.upload([memo(OTHER)])
    n = len(box.batches)
    assert c.held([SHA]) == {"held": [], "missing": [SHA], "partial": {}}
    body = fails(409, "missing_blobs", c.upload, [memo()])
    assert (body["missing"], body["detail"]) == ([SHA], "引用的 1 个文件还没传全：传完再送这一批") and len(box.batches) == n
    assert c.put_chunk(SHA, 0, len(AAC), AAC[:900]) == {"status": "partial", "received": 900, "size": len(AAC)}


def test_the_same_recording_from_two_phones_is_sent_twice_and_kept_once(box):
    a, b = box.client(), box.client()
    a.put_file(AAC)
    a.upload([memo()])
    assert b.put_file(AAC) == SHA and b.held([SHA])["held"] == [SHA]
    a.upload([visit()])                                 # 中间别的批次、清理都不能把它刚传完的忘了
    assert b.upload([memo(OTHER)])["new"] == 1 and stored(box) and parts(box) == []


def test_a_file_registered_as_something_else_cannot_become_a_recording(box):
    """每个字节都传了一遍也不行；说法和类型不对一样。"""
    c = box.client()
    shelve(box, AAC, "message/rfc822")
    fails(422, "wrong_type", c.put_file, AAC)
    assert box.db.blobs[SHA]["mime"] == "message/rfc822" and not box.db.uploaded and parts(box) == []
    fails(409, "missing_blobs", c.upload, [memo()])


def test_without_the_grant_a_batch_says_nothing_about_files_or_earlier_marks(box, swept):
    """没有的文件、别的手机的、晚到的，不准以后回答一样；它自己先传上来的、没有记录用的，马上删，和收件的那一步一样。"""
    c, other = box.client(), box.client()
    c.upload([marker(OTHER)])
    c.put_file(AAC)
    theirs = adts(3000)
    other.put_file(theirs)
    box.deny("iphone:voice")
    n = len(box.db.records)
    rows = [memo(), memo(sha="0" * 64), memo(sha=hashlib.sha256(theirs).hexdigest()), memo(OTHER), marker(OTHER)]
    said = [fails(403, "not_authorized", c.upload, [r]) for r in rows]
    assert all(x == said[0] for x in said) and [d["source"] for d in said[0]["denied"]] == ["iphone:voice"]
    assert set(map(str, swept)) == {str(("drop_unused", [SHA], c.device_id))} and len(box.db.records) == n


def test_held_needs_the_grant(box):
    c = box.client()
    c.put_file(AAC)
    box.deny("iphone:voice", "retain")
    assert fails(403, "not_authorized", c.held, [SHA])["denied"] == [
        {"source": "iphone:voice", "activity": "retain", "party": "this-machine", "reason": "denied"}]


@pytest.mark.parametrize("change", [
    {"blobs": None}, {"blobs": []}, {"blobs": [{}]}, {"blobs": "x"}, {"blobs": memo()["blobs"] * 2}, {"ext_id": "M-1"}, {"ext_id": NOTE.upper()}, {"ext_id": 7},
    *({"blobs": [{**memo()["blobs"][0], **b}]} for b in ({"mime": "audio/mp4"}, {"role": "preview"}, {"name": f"{OTHER}.aac"}, {"sha256": "x"}, {"sha256": 1}, {"x": 1}))])
def test_a_recording_names_exactly_its_own_file(box, change):
    c = box.client()
    c.put_file(AAC)
    fails(422, "bad_batch", c.upload, [{**memo(), **change}])
    assert not box.batches and c.upload([memo()])["new"] == 1


@pytest.mark.parametrize("extra", [{"blobs": memo()["blobs"]}, {"blobs": []}, {"gone": True}, {"gone": False}])
def test_only_recordings_carry_files_or_the_retirement_mark(box, extra):
    c = box.client()
    c.put_file(AAC)
    for r in (visit(), note("iphone:manual")):
        fails(422, "bad_batch", c.upload, [{**r, **extra}])
    fails(422, "bad_batch", box.client("macos").upload, [{**note("mac:manual"), **extra}])
    assert not box.batches


# ───────────── 手机上删了的录音 ─────────────

def recorded(box, c, ext_id: str = NOTE) -> None:
    c.put_file(AAC)
    assert c.upload([memo(ext_id)])["new"] == 1


ONE_REFUSED = {"records": 1, "new": 0, "same": 0, "refused": 1}


def test_the_phone_retires_its_own_recording(box):
    c = box.client()
    box.show("iphone:voice")
    recorded(box, c)
    assert c.upload([marker()]) == {"records": 1, "new": 1, "same": 0, "refused": 0}
    assert (box.db.records[-1]["gone"], box.db.records[-1]["payload"], box.db.records[-1]["blobs"]) == (True, {}, [])
    # 只是藏起来：原来那条和文件都还在，彻底删要本人在 Mac 上做；也不算“彻底删了”
    assert box.db.records[0]["payload"]["stop"] == "user" and stored(box) and c.memos([NOTE]) == []


@pytest.mark.parametrize("captured", [T + 1000, T + 9_000_000])
def test_a_late_recording_does_not_come_back(box, captured):
    """标记先到、录音后到，采集时刻比标记早、比标记晚都一样：不收，总账不动。同一批里别的照收，算得上数。文件没传也不催。"""
    c = box.client()
    assert c.upload([marker()])["new"] == 1
    late = {**memo(), "t_captured_ms": captured}
    assert c.upload([late]) == ONE_REFUSED and len(box.db.records) == 1
    assert c.upload([late, visit()]) == {"records": 2, "new": 1, "same": 0, "refused": 1}
    assert [r["kind"] for r in box.db.records] == ["voice.memo", "location.visit"]


@pytest.mark.parametrize("sent, first", [
    ([memo()], [marker(t_event_ms=T + 1)]), ([marker(t_event_ms=T + 1), memo()], []), ([memo(), marker(t_event_ms=T + 1)], [])])
def test_a_marker_for_another_start_retires_nothing(box, sent, first):
    """编号一样、开始的时刻不一样：说不准是不是同一条。回 422，手机留着，不能叫它删。"""
    c = box.client()
    c.put_file(AAC)
    if first:
        c.upload(first)
    n = len(box.db.records)
    fails(422, "bad_batch", c.upload, sent)
    assert len(box.db.records) == n


def test_another_phones_marker_retires_nothing(box):
    """别的手机抢先拿这个编号说删了：这台的录音回 422，留在手机上，不当成删了的。它自己的标记也一样。"""
    c, other = box.client(), box.client()
    assert other.upload([marker()])["new"] == 1
    c.put_file(AAC)
    for rows in ([memo()], [marker(), memo()], [marker()], [visit(), memo()]):
        fails(422, "bad_batch", c.upload, rows)
    assert [r["device_id"] for r in box.db.records] == [other.device_id]
    assert other.upload([memo()]) == ONE_REFUSED


@pytest.mark.parametrize("order", [("other", "own"), ("own", "other")])
def test_an_old_ledger_with_two_devices_under_one_number_retires_nothing(box, order):
    """以前混着两台设备的编号：别的设备先用的，这台自己说过删了也不算；这台先用的、说删了的却是别的设备，也不算。"""
    c, other = box.client(), box.client()
    first, second = ({"own": c, "other": other}[x].device_id for x in order)
    row = ingest.parse_batch(json.dumps(marker()).encode(), 10_000).records[0]
    box.db.put(first, row)
    box.db.records.append({**box.db.records[0], "device_id": second})
    if order[0] == "own":
        box.db.records[0].update(erased_by=7)             # 这台自己的那一版没了，剩下的是别的设备说的
    c.put_file(AAC)
    fails(422, "bad_batch", c.upload, [{**memo(), "t_event_ms": T, "t_event_end_ms": T + 500}])
    assert len(box.db.records) == 2


def test_a_batch_that_is_all_late_still_needs_the_grant_and_the_device(box, monkeypatch):
    """整批都晚到，不经过收件：准不准、吊销没有，在看总账的同一个事务里拿着锁查。"""
    c, real = box.client(), uploads.settle
    c.upload([marker()])
    box.db.ran.clear()
    assert c.upload([memo()]) == ONE_REFUSED
    at = [next(i for i, q in enumerate(box.db.ran) if q.startswith(head)) for head in (
        "SELECT pg_advisory_xact_lock", "SELECT 1 FROM devices WHERE device_id = %s AND revoked_at IS NULL FOR SHARE", "授权", "SELECT ext_id, device_id, t_event, gone")]
    assert at == sorted(at)
    box.deny("iphone:voice", "retain")
    fails(403, "not_authorized", c.upload, [memo()])
    del box.decisions["iphone:voice", "retain", authorization.HERE]
    seen = []

    def late(*args):
        box.revoke(c)
        try:
            return real(*args)
        except uploads.Refused as e:
            seen.append(e.error)
            raise
    monkeypatch.setattr(uploads, "settle", late)
    with pytest.raises(OuterError) as e:
        c.upload([memo()])
    assert e.value.status == 401 and seen == ["revoked"]


def test_a_recording_and_its_marker_in_one_batch(box):
    """照先后：录音在前，和分两批送一样，收下再藏起来；标记在前，录音是晚到的。"""
    c = box.client()
    c.put_file(AAC)
    assert c.upload([memo(), marker()]) == {"records": 2, "new": 2, "same": 0, "refused": 0}
    assert c.upload([marker(OTHER), memo(OTHER)]) == {"records": 2, "new": 1, "same": 0, "refused": 1}
    assert [(r["ext_id"], r["gone"]) for r in box.db.records] == [(NOTE, False), (NOTE, True), (OTHER, True)]


def test_a_resent_original_is_the_same_and_a_changed_one_is_not_dropped(box):
    """收下过、后来手机上删了的：原样重送还是那一条，照答；换了内容、换了采集时刻的说不准，回 422，不能叫手机删。"""
    c = box.client()
    recorded(box, c)
    c.upload([marker()])
    assert c.upload([memo()])["refused"] == 0 and c.upload([memo(), visit()]) == {"records": 2, "new": 1, "same": 1, "refused": 0}
    assert c.upload([marker(), memo()]) == {"records": 2, "new": 0, "same": 2, "refused": 0}              # 标记在同一批里、在前面也一样
    n = len(box.db.records)
    for change in ({"payload": {"duration_s": 0.5, "stop": "user"}}, {"t_captured_ms": T + 9_000_000}):
        fails(422, "bad_batch", c.upload, [{**memo(), **change}])
    assert len(box.db.records) == n


def test_a_recording_erased_on_the_mac_is_not_asked_for_again(box):
    """本人彻底删了、手机没收到第一次的回答，和别的凑成一批再送：直接算不收，不叫它把删掉的录音再传一遍。开始的时刻不一样的还是 422。"""
    c = box.client()
    recorded(box, c)
    box.db.erase(NOTE)
    assert SHA not in box.db.blobs
    assert c.upload([memo(), visit()]) == {"records": 2, "new": 1, "same": 0, "refused": 1}
    fails(422, "bad_batch", c.upload, [{**memo(), "t_event_ms": T + 1}])
    assert fails(409, "missing_blobs", c.upload, [memo(OTHER)])["missing"] == [SHA]


def test_nothing_comes_between_looking_and_storing(box, monkeypatch):
    """录音查过、还没存的时候标记不能插进来，不然晚到的会当成对不上的：从看总账到存完拿着同一把锁。"""
    c, did, settle, append = box.client(), [], uploads.settle, ingest.append_batch

    @contextmanager
    def lock():
        did.append("拿")
        yield
        did.append("放")
    monkeypatch.setattr(uploads, "settle", lambda *a: did.append("看") or settle(*a))
    monkeypatch.setattr(ingest, "append_batch", lambda *a, **kw: did.append("存") or append(*a, **kw))
    c.put_file(AAC)
    monkeypatch.setattr(box.app, "batch_lock", lock())
    c.upload([memo()])
    assert did == ["拿", "看", "存", "放"]


@pytest.mark.parametrize("change", [{"gone": False}, {"gone": 1}, {"payload": {"x": 1}}, {"payload": []}, {"payload": None}, {"blobs": []}, {"blobs": memo()["blobs"]},
                                    {"t_captured_ms": None}, {"t_captured_ms": T + 0.5}, {"t_event_ms": True}, {"t_event_ms": 1 << 60}, {"t_event_end_ms": T + 1},
                                    {"tz_offset_min": 0}, {"ext_id": "M-1"}, {"kind": "voice.note"}])
def test_a_marker_carries_nothing_else(box, change):
    fails(422, "bad_batch", box.client().upload, [marker(**change)])
    assert not box.batches


def test_a_marker_has_to_match_the_original(box):
    """别的手机送的、开始的时刻不一样、采集得比录音早（藏不住它）：不收，说法一样。"""
    c, other = box.client(), box.client()
    recorded(box, c)
    said = {fails(422, "bad_batch", who.upload, [m])["detail"] for who, m in (
        (other, marker()), (c, marker(t_event_ms=T + 1)), (c, marker(t_captured_ms=T + 999)))}
    assert len(said) == 1 and len(box.db.records) == 1
    fails(422, "bad_batch", box.client("macos").upload, [marker()])
    assert c.upload([marker()])["new"] == 1


# ───────────── Mac 上彻底删了的 ─────────────

ERASED = [{"ext_id": NOTE, "status": "erased"}]


def test_a_phone_paired_again_still_hears_what_was_erased(box):
    """换了钥匙、重新配对，同一台手机是新的编号：以前传的照样问得到。没删的、手机自己删的、没收到过的都不提，分不出来；没问到的也不说。"""
    c = box.client()
    c.put_file(AAC)
    ids = {k: f"{i}b3c5d7e-1f20-4a31-8b42-9c53ad64be75" for i, k in enumerate(("kept", "erased", "retired", "both", "unknown", "unasked"))}
    c.upload([memo(ids[k]) for k in ("kept", "erased", "retired", "both", "unasked")])
    c.upload([marker(ids["retired"]), marker(ids["both"])])
    for k in ("erased", "both", "unasked"):
        box.db.erase(ids[k])
    cli.reset_keys(box.db, box.settings)
    box.app.notified("keys")
    with pytest.raises(OuterError):
        c.hello()
    again = box.client()
    asked = [ids[k] for k in ("kept", "erased", "retired", "both", "unknown")]
    assert again.device_id != c.device_id
    fails(403, "not_authorized", again.memos, asked)
    box.show("iphone:voice")
    assert again.memos(asked) == again.memos(asked, "voice.memo") == [{"ext_id": ids["erased"], "status": "erased"}, {"ext_id": ids["both"], "status": "erased"}]


def test_erasures_are_told_apart_by_kind_and_by_source(box):
    """同一个编号在录音、手记、更正里，在手机和 Mac 上，各是各的：删了哪一个只说哪一个。"""
    phone, mac = box.client(), box.client("macos")
    box.show("*")
    recorded(box, phone)
    phone.upload([note("iphone:manual"), correction("iphone:manual")])
    mac.upload([note("mac:manual"), correction("mac:manual")])

    def told() -> list[list[str]]:
        return [[m["ext_id"] for m in c.memos([OTHER, NOTE], kind)] for c, kind in (
            (phone, None), (phone, "owner.note"), (phone, "owner.correction"), (mac, "owner.note"), (mac, "owner.correction"))]
    assert told() == [[], [], [], [], []]
    box.db.erase(NOTE, "iphone:manual", "owner.note")
    assert told() == [[], [NOTE], [], [], []]
    box.db.erase(OTHER, "mac:manual", "owner.correction")
    assert told() == [[], [NOTE], [], [], [OTHER]]
    box.db.erase(NOTE)
    assert told() == [[NOTE], [NOTE], [], [], [OTHER]]
    status, body = phone.exchange("POST", "/v1/memos", {"kind": "owner.note", "ext_ids": [NOTE]})
    assert (status, body) == (200, {"memos": ERASED})                  # 只有编号和 erased，没有别的


def test_a_mac_asks_only_about_what_it_can_send(box):
    mac = box.client("macos")
    box.show("*")
    fails(403, "forbidden", mac.memos, [NOTE])                         # 不写 kind 是录音，只有 iPhone 能问
    fails(403, "forbidden", mac.memos, [NOTE], "voice.memo")
    assert mac.memos([NOTE], "owner.note") == []


LONG_AGO = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("decided, reason", [
    ([], "not_authorized"), ([("iphone:voice", "*", "allow", None)], "not_authorized"), ([("mac:manual", "*", "allow", None)], "not_authorized"),
    ([("iphone:manual", "别的设备", "allow", None)], "not_authorized"), ([("iphone:manual", "*", "revoke", None)], "revoked"),
    ([("iphone:manual", "*", "allow", LONG_AGO)], "expired"), ([("iphone:manual", "*", "allow", None), ("iphone:manual", "这台", "revoke", None)], "revoked"),
    ([("*", "*", "deny", None), ("iphone:manual", "这台", "allow", None)], "denied")])
def test_without_an_explicit_grant_nothing_is_said(box, decided, reason):
    """没写过也不答：403，删没删的说法一样。别的来源、别的设备的授权不算。"""
    c, other = box.client(), box.client()
    c.upload([note("iphone:manual")])
    box.db.erase(NOTE, "iphone:manual", "owner.note")
    for source, party, effect, expires in decided:
        box.show(source, {"这台": c.device_id, "别的设备": other.device_id}.get(party, party), effect, expires)
    said = [fails(403, "not_authorized", c.memos, [x], "owner.note") for x in (NOTE, OTHER)]
    assert said[0] == said[1] and said[0]["denied"] == [{"source": "iphone:manual", "activity": "access", "party": c.device_id, "reason": reason}]


@pytest.mark.parametrize("source, party", [("iphone:manual", "这台"), ("iphone:manual", "*"), ("*", "这台"), ("*", "*")])
def test_any_grant_that_covers_the_source_and_the_device_will_do(box, source, party):
    """采集、保留收回了照样答，不然删掉的又会留在设备上。"""
    c = box.client()
    c.upload([note("iphone:manual")])
    box.db.erase(NOTE, "iphone:manual", "owner.note")
    box.show(source, c.device_id if party == "这台" else party)
    box.deny("iphone:manual")
    box.deny("iphone:manual", "retain")
    assert c.memos([NOTE], "owner.note") == ERASED


def test_asking_takes_whole_numbers_and_nothing_wider(box):
    c = box.client()
    box.show("*")
    many = [f"{i:08x}-1f20-4a31-8b42-9c53ad64be75" for i in range(uploads.MAX_IDS + 1)]
    for kind in (None, "owner.note", "owner.correction", "voice.memo"):
        assert c.memos(many[1:], kind) == []
        for bad in ([], [NOTE, NOTE], [1], [""], ["%"], [NOTE[:8]], [NOTE.upper()], [NOTE + "\n"], many, None):
            fails(400, "bad_request", c.memos, bad, kind)
    for body in ({}, {"kind": "owner.note"}, {"ext_ids": [NOTE], "device_id": "x"}, {"ext_ids": [NOTE], "source": "iphone:voice"},
                 *({"ext_ids": [NOTE], "kind": k} for k in (None, "", "location.visit", "activity.interval", "chat.message", ["owner.note"], 1))):
        fails(400, "bad_request", c.call, "POST", "/v1/memos", body)


# ───────────── 同一个键写两次；不抄送来的东西 ─────────────

def raw_exchange(c: Client, text: str) -> tuple[int, dict]:
    """信封的字节照给的原样封，不经 json.dumps。"""
    plain, cfg = text.encode(), wire.parse_ohttp_keys(c.ohttp_keys)[0]
    body, ctx, enc = wire.seal_request(cfg["pub"], cfg["key_id"], [plain + b" " * (-len(plain) % wire.REQ_BLOCK)])
    r = c.http.post(c.url, content=body, headers=wire.signed_headers(body, c.sign_key, c.device_id, c.created()))
    assert r.status_code == 200
    opener = wire.ResponseOpener(ctx, enc)
    status, obj, _ = (opener.feed(r.content) + opener.close()).split(b"\n")
    return json.loads(status)["status"], json.loads(obj)


ROW = '"source":"iphone:manual","kind":"owner.note","ext_id":"%s","t_event_ms":%d,"payload":{"text":"a"}' % (NOTE, T)
BATCH = '{"method":"POST","path":"/v1/batches","body":{"records":[{%s}]}}'


@pytest.mark.parametrize("text", [
    '{"method":"GET","path":"/v1/hello",' + (BATCH % ROW)[1:],
    '{"method":"POST","path":"/v1/batches","body":{"records":[],"records":[{%s}]}}' % ROW,
    BATCH % ('"source":"mac:screen",' + ROW), BATCH % (ROW + ',"kind":"owner.note"'),
    BATCH % ROW.replace('"text":"a"', '"text":"a","text":"b"'), BATCH % ROW.replace('"text":"a"', '"zzz":{"q":[{"k":1,"k":1}]}'),
    BATCH % ROW.replace('"text":"a"', '"zzz":NaN'), BATCH % ROW.replace('"text":"a"', '"zzz":-Infinity'), BATCH % ROW.replace('"a"', "[" * 100_000), BATCH % ROW + "x",
], ids=["信封", "正文", "记录的头", "记录的尾", "payload", "很里面", "NaN", "无穷大", "套得太深", "后面有多余的"])
def test_a_key_written_twice_anywhere_is_refused(box, text):
    status, body = raw_exchange(box.client(), text)
    assert (status, body) == (400, {"error": "bad_request", "detail": "信封不是合法的 JSON，或者同一个键写了两次"}) and not box.batches


def test_unknown_envelope_and_hello_fields_are_not_ignored(box):
    c = box.client()
    status, body = raw_exchange(c, '{"private_field":"example",' + (BATCH % ROW)[1:])
    assert status == 400 and "private_field" not in str(body) and not box.batches
    fails(400, "bad_request", c.call, "POST", "/v1/hello", {"app_version": "1", "os_version": "1", "private_field": 2})


def test_the_same_batch_written_once_is_taken(box):
    assert raw_exchange(box.client(), BATCH % ROW)[1]["new"] == 1


def test_refusals_never_repeat_what_was_sent(box, caplog):
    """字段名、来源、路径、值都不抄进回答和日志。"""
    c, odd = box.client(), "zq9secret"
    caplog.set_level("INFO", "local_helper.secretary")
    c.put_file(AAC)
    asks = [("POST", f"/v1/{odd}", {}), ("PUT", f"/v1/blobs/sha256:{SHA}", {odd: 1, "source": odd}), ("PUT", f"/v1/blobs/sha256:{SHA}", {"offset": 0, "size": 9, "source": "iphone:voice", "mime": odd}),
            ("POST", "/v1/blobs/held", {"sha256": [odd]}), ("POST", "/v1/memos", {"ext_ids": [odd]}), ("POST", "/v1/memos", {odd: 1}), ("POST", "/v1/memos", {"kind": odd, "ext_ids": [NOTE]}), ("POST", "/v1/hello", {"app_version": 1, odd: odd}),
            *(("POST", "/v1/batches", {"records": [good, r]}) for good in [visit()] for r in (
                {**visit(), odd: odd}, {**visit(), "t_event_ms": odd}, {**visit(), "tz_offset_min": odd}, {**visit(), "local_helper_batch": 1, "cursors": {odd: 1}},
                record(odd, "location.visit"), record("iphone:location", odd), {odd: 1}, odd, {**memo(), odd: 1}, {**memo(), "ext_id": odd}, {**marker(), odd: 1}))]
    for method, path, body in asks:
        status, out = c.exchange(method, path, body)
        assert status in (400, 404, 422) and odd not in json.dumps(out, ensure_ascii=False), (path, out)
        if path == "/v1/batches":
            assert [b["line"] for b in out["bad"]] == [2]
    assert odd not in caplog.text and not box.batches


# ───────────── 清理 ─────────────

@pytest.fixture()
def swept(monkeypatch) -> list:
    """erase.py 换成假的：记下叫了它什么，按先后。"""
    calls = []
    fake = SimpleNamespace(drop_unused=lambda conn, store, shas, device_id=None: calls.append(("drop_unused", shas, device_id)), sweep_unused=lambda conn: calls.append("sweep_unused") or ["blobs/x"],
                           finish_files=lambda conn, store: calls.append("finish_files"))
    monkeypatch.setitem(sys.modules, "local_helper.erase", fake)
    monkeypatch.setattr(local_helper, "erase", fake, raising=False)
    return calls


def test_what_nothing_follows_is_cleaned_up(box, swept):
    """每次清理都扫一遍传完一天没有记录用的（erase.sweep_unused），再把文件删掉。吊销了的设备，传到一半的、传完没用上的马上清。"""
    a, b, two = box.client(), box.client(), adts(3000)
    sha = hashlib.sha256(two).hexdigest()
    a.put_file(AAC)                                    # 传完了，还没有记录
    a.put_chunk(sha, 0, 3000, two[:2000])
    b.put_chunk(sha, 0, 3000, two[:1000])
    assert uploads.gc(box.db, box.store) == (0, 1) and len(parts(box)) == 2 and swept == ["sweep_unused", "finish_files"]
    swept.clear()
    box.revoke(a)
    assert uploads.gc(box.db, box.store) == (1, 2) and swept == [("drop_unused", [SHA], None), "sweep_unused", "finish_files"]
    assert parts(box) == [f"{uploads.PART}{b.device_id}-{sha}"]
    box.db.uploads[b.device_id, sha]["at"] -= uploads.KEEP + timedelta(minutes=1)
    assert uploads.gc(box.db, box.store)[0] == 1 and parts(box) == []


def test_a_revoked_phones_file_someone_still_uses_stays(box, swept):
    a, b = box.client(), box.client()
    recorded(box, a)
    b.put_file(AAC)
    box.revoke(b)
    uploads.gc(box.db, box.store)
    assert swept == ["sweep_unused", "finish_files"] and stored(box)


def test_halves_go_when_the_grant_does(box, swept):
    c = box.client()
    c.put_chunk(SHA, 0, len(AAC), AAC[:1000])
    box.deny("iphone:voice", "retain")
    assert uploads.gc(box.db, box.store)[0] == 1 and not box.db.uploads and parts(box) == []


def test_halves_nobody_recorded_go_after_a_day(box, swept):
    """写进去了、没提交就断了的第一块：表里没有它。"""
    c = box.client()
    c.put_chunk(SHA, 0, len(AAC), AAC[:1000])
    tmp, old = Path(box.store.tmp_dir()), time.time() - uploads.KEEP.total_seconds() - 60
    for name in (f"{uploads.PART}{c.device_id}-{'a' * 64}", f"{uploads.PART}{c.device_id}-{'b' * 64}", "别的临时文件"):
        (tmp / name).write_bytes(b"x")
    for name in (f"{uploads.PART}{c.device_id}-{'a' * 64}", f"{uploads.PART}{c.device_id}-{SHA}", "别的临时文件"):
        os.utime(tmp / name, (old, old))
    assert uploads.gc(box.db, box.store)[0] == 1
    assert parts(box) == sorted([f"{uploads.PART}{c.device_id}-{'b' * 64}", f"{uploads.PART}{c.device_id}-{SHA}", "别的临时文件"])


# ───────────── 钥匙、命令 ─────────────

def test_keys_rotate_and_reset(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(keys, "subprocess", SimpleNamespace(run=lambda cmd, **k: calls.append(cmd[:2]) or SimpleNamespace(stdout="[Included] ")))
    root, now = tmp_path / "secretary", datetime(2027, 1, 1, tzinfo=timezone.utc)
    k = keys.Keys(root)
    assert k.rotate(now) and [x.id for x in k.ohttp] == [1] and not k.rotate(now + timedelta(days=30))
    assert calls[:2] == [["tmutil", "isexcluded"], ["tmutil", "addexclusion"]]
    assert root.stat().st_mode & 0o777 == 0o700 and k.ohttp[0].path.stat().st_mode & 0o777 == 0o600
    push = {root / n: b"not a key" for n in ("push-1-20261101T000000Z.pem", "push-2-20261225T000000Z.pem", "AuthKey_X.p8")}
    for f, text in push.items():
        f.write_bytes(text)                        # 不是钥匙：读了就会出错
    k.load()
    assert k.rotate(now + timedelta(days=31)) and [x.id for x in k.ohttp] == [2, 1]
    assert k.gateway(1) and wire.parse_ohttp_keys(k.ohttp_keys())[0]["key_id"] == 2
    assert k.rotate(now + timedelta(days=61)) and [x.id for x in k.ohttp] == [2] and k.gateway(1) is None
    k.reset(now + timedelta(days=62))
    assert [x.id for x in k.ohttp] == [3] and set(root.iterdir()) == {*push, k.ohttp[0].path}
    assert {f: f.read_bytes() for f in push} == push         # 以前推送用的：过了期、换了钥匙也不动


def test_reset_keys_sends_paired_devices_back_to_pairing(box):
    c = box.client()
    cli.reset_keys(box.db, box.settings)
    box.app.notified("keys")
    with pytest.raises(OuterError) as e:
        c.hello()
    assert (e.value.status, e.value.problem) == (400, "ohttp-key")
    assert box.client().hello()


def test_commands(box, monkeypatch, capsys):
    monkeypatch.setattr(cli, "make_pool", lambda dsn, max_size: box.db)
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls: box.settings))
    monkeypatch.setattr(auth, "revoke_device", lambda conn, did: f"吊销了 {did}")
    assert cli.main(["devices"]) == 0 and "还没有配对过的设备" in capsys.readouterr().out
    c = box.client("macos")
    assert cli.main(["devices"]) == 0 and c.device_id in capsys.readouterr().out
    assert cli.main(["revoke", c.device_id]) == 0 and c.device_id in capsys.readouterr().out
    assert cli.main(["pair"]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("{"))
    assert Client.from_invite(line, http=httpx.Client(transport=box)).pair("x")
    for gone in ("push-test", "remind", "beat", "consent"):
        with pytest.raises(SystemExit) as e:
            cli.main([gone])
        assert e.value.code == 2


def test_the_pairing_command_makes_keys_when_there_are_none(box, tmp_path):
    s, out = Settings(secretary_dir=str(tmp_path / "fresh")), io.StringIO()
    inv = cli.pair(box.db, s, out)
    assert wire.parse_ohttp_keys(wire.unb64(inv["ohttp_keys"]))[0]["key_id"] == 1 and inv["url"] == ""
    assert "LOCAL_HELPER_SECRETARY_URL" in out.getvalue()
