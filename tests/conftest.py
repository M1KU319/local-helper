"""测试环境：真实的 PostgreSQL（每个测试前清空重建，只能是测试库，见 testdb.py）+ 临时目录当文件存储。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import httpx
import jsonschema
import pytest
import testdb
from basalt import QWEN, listing
from fastapi.testclient import TestClient
from testdb import DSN

from local_helper import auth
from local_helper.api import create_app
from local_helper.client import Client
from local_helper.config import Settings
from local_helper.embedder import FakeEmbedder
from local_helper.projections import Ctx, run_all
from local_helper.vision import Vision

VISION_MODEL = QWEN


def pytest_configure(config) -> None:
    testdb.forget_env()


def sse(text: str, usage: dict, finish: str = "stop") -> list[bytes]:
    """Basalt 的流式回答：等的时候 keep-alive，原文一个字符一块（转义都切在中间），finish_reason，token 数，[DONE]。"""
    events = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
              *({"choices": [{"index": 0, "delta": {"content": c}, "finish_reason": None}]} for c in text),
              {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": None}, {"choices": [], "usage": usage}]
    return [b": keep-alive\n\n", *(f"data: {json.dumps(e)}\n\n".encode() for e in events), b"data: [DONE]\n\n"]


def reply(body: dict, ans: object, **usage) -> httpx.Response:
    """假的本地模型照 Basalt 回答，一律流式。每个请求都要带 JSON Schema，回答照着它（真的服务写不出别的样子）；
    ans 是字符串：断在半截的回答，原样给。"""
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    if not isinstance(ans, str):
        jsonschema.validate(ans, fmt["json_schema"]["schema"])
    text, finish = (ans, "length") if isinstance(ans, str) else (json.dumps(ans), "stop")
    assert body["stream"] and body["stream_options"] == {"include_usage": True}
    return httpx.Response(200, content=b"".join(sse(text, usage or {"prompt_tokens": 100, "completion_tokens": 20}, finish)),
                          headers={"content-type": "text/event-stream"})


def serving(handle) -> httpx.MockTransport:
    """假的本地模型服务：有哪些型号、一段字几个 token 照 basalt.py 答，别的交给 handle。"""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json=listing(VISION_MODEL))
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": list(range(len(json.loads(request.content)["content"])))})
        return handle(request)
    return httpx.MockTransport(answer)


def no_model_calls(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"投影器不该调看图模型：{request.method} {request.url}")


class Writer(Client):
    """A collector. Tests that are not about permissions do not name the source of a file."""

    def put_blob(self, data: bytes, mime: str | None = None, *, source: str = "mac:files") -> str:
        return super().put_blob(data, mime, source=source)


@dataclass
class Env:
    http: TestClient
    w: Client            # 只有写权限的采集端
    r: Client            # 只有读权限的秘书
    pool: object
    ctx: Ctx
    embedder: FakeEmbedder   # 数得出一共送进“模型”多少段文字（texts_embedded）

    def project(self) -> dict:
        return run_all(self.pool, self.ctx)

    def scalar(self, sql: str, *args):
        """第一行的第一列；没有行：None（wait(lambda: scalar(...)) 等后台线程写出那一行时，写出来以前就是没有行）。"""
        with self.pool.connection() as conn:
            row = conn.execute(sql, args).fetchone()
            return row and next(iter(row.values()))


@pytest.fixture(autouse=True)
def no_weekly(request, monkeypatch):
    """每周的数只在星期一的心跳里发：别的测试拨的钟（或今天）落在星期一时，会多出一条主动消息、一次推送、一条留底。
    只有标了 weekly 的测试照常发，别的都不发，今天星期几都一样。"""
    if "weekly" not in request.keywords:
        from local_helper.secretary import learn
        monkeypatch.setattr(learn, "weekly", lambda app, now: False)


@pytest.fixture()
def env(tmp_path, request):
    try:
        testdb.fresh(DSN)
        if "unapproved" not in request.keywords:
            testdb.approve(DSN)
    except (testdb.NotATestDatabase, testdb.InUse) as e:
        request.session.shouldfail = str(e)                 # 后面的一项都不跑
        raise
    embedder = FakeEmbedder()
    (tmp_path / "archive").mkdir()
    (tmp_path / "词典.md").write_text("# 词典\n")       # 空词典；要名字的测试自己重写这个文件
    # stale_hours：编的记录多是几天前的。屏幕记录断了多久才说一句，由测它的那几项自己设
    settings = Settings(dsn=DSN, stale_hours=24 * 30, blob_dir=str(tmp_path / "archive"), diary_dir=str(tmp_path / "总结"),
                        dictionary=str(tmp_path / "词典.md"), erase_rules=str(tmp_path / "删除规则.md"),
                        about_me=str(tmp_path / "关于我.md"), habits=str(tmp_path / "我的习惯.md"), checklist=str(tmp_path / "检查清单.md"),
                        secretary_dir=str(tmp_path / "secretary"), errand_dir=str(tmp_path / "errand"))
    app = create_app(settings, embedder=embedder)
    # 看图描述、总结的投影器开着；模型只在后台活里调（test_screen_descriptions.py 换成假的模型服务），投影器本身不调
    app.state.ctx.vision = Vision(testdb.MODEL, VISION_MODEL, transport=httpx.MockTransport(no_model_calls))
    app.state.ctx.dictionary = Path(settings.dictionary)   # 转写的后台活认备忘里的名字用（homophones.py）
    app.state.ctx.sends_out = True                         # 当作配了云端：后台找名字
    with TestClient(app) as http:
        pool = app.state.pool
        with pool.connection() as conn, conn.transaction():
            dev = auth.create_device(conn, "测试设备", "server")
            wt = auth.create_token(conn, dev, ["write"])
            rt = auth.create_token(conn, dev, ["read"])
        yield Env(http, Writer(token=wt, http=http), Client(token=rt, http=http), pool,
                  app.state.ctx, embedder)


def ms(iso: str) -> int:
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def note(ext_id: str, text: str, t: str = "2026-12-01T08:00:00", **extra) -> dict:
    return {"source": "iphone:notes", "kind": "note", "ext_id": ext_id, "t_event_ms": ms(t),
            "payload": {"text": text}, **extra}


def frame(t: str, app: str, window: str | None, text: str | None, url: str | None = None,
          display: str = "monitor_3", **extra) -> dict:
    """一条 Screenpipe 搬运器发的屏幕帧（格式见 docs/screen-capture.md）。"""
    return {"source": "mac:screen", "kind": "screen.frame", "ext_id": f"{display}-{ms(t)}", "t_event_ms": ms(t),
            "payload": {"app": app, "window": window, "url": url, "text": text, "text_source": "accessibility",
                        "display": display, "trigger": "idle", "screenpipe_frame_id": ms(t) % 100000}, **extra}


def make_eml(subject: str, body: str, *, sender="noreply@example.com", to="me@example.com",
             date="Thu, 03 Dec 2026 21:30:00 +0000", html: str | None = None,
             message_id: str | None = None) -> bytes:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"], m["Date"] = subject, sender, to, date
    m["Message-ID"] = message_id or f"<{abs(hash((subject, body)))}@example.com>"
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype="html")
    return m.as_bytes()


def email_record(client: Client, raw: bytes, *, source="mail:me@example.com", t="2026-12-03T21:30:00",
                 ext_id: str | None = None) -> tuple[dict, dict]:
    """返回（一条 email 记录，它引用的文件表）。"""
    import hashlib

    sha = hashlib.sha256(raw).hexdigest()
    rec = {
        "source": source, "kind": "email", "ext_id": ext_id or sha, "t_event_ms": ms(t),
        "payload": {"mailbox": "INBOX"},
        "blobs": [{"sha256": sha, "role": "original", "mime": "message/rfc822"}],
    }
    return rec, {sha: (raw, "message/rfc822")}
