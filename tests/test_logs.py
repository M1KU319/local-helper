"""日志文件里没有他的话、模型的话：出错只写类型和行号，8090 的访问日志不写查询串（里面是他搜的词）。彻底删除管不到日志。
照正式的参数起真的 uvicorn，把它写到日志里的全收下来看。话全是编的。"""

from __future__ import annotations

import logging
import os
import sys
import threading
from contextlib import contextmanager
from urllib.parse import quote

import anyio
import httpx
import plists
import pytest
import uvicorn
from conftest import note
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_secretary import lh  # noqa: F401 —— 夹具

from local_helper import auth, gateway, query
from local_helper.secretary import server
from local_helper.secretary.client import OuterError
from local_helper.vision import BadAnswer

SECRET = "李小满的药在银杏路"


@contextmanager
def serving(app):
    """8090，照 plist 的参数；日志交给 caplog（log_config=None：uvicorn 不自己配）。"""
    s = uvicorn.Server(plists.config("api", app, port=0, lifespan="off", log_config=None, log_level="info"))
    t = threading.Thread(target=s.run, daemon=True)
    t.start()
    while not s.started:
        t.join(0.01)
        assert t.is_alive()
    yield f"http://127.0.0.1:{s.servers[0].sockets[0].getsockname()[1]}"
    s.should_exit = True
    t.join(10)


def boom(*_a, **_k):
    raise RuntimeError(f"编的：DETAIL: {SECRET}")


def logged(caplog) -> str:
    """服务写到日志里的（测试自己的 httpx 客户端写的不算）。"""
    return "\n".join(caplog.handler.format(r) for r in caplog.records if r.name != "httpx")


def clean(text: str) -> bool:
    return SECRET not in text and quote(SECRET) not in text and "Traceback" not in text


@pytest.fixture()
def chat(env):
    with env.pool.connection() as conn, conn.transaction():
        return {"Authorization": f"Bearer {auth.create_token(conn, auth.create_device(conn, '编的', 'server'), ['chat', 'read'])}"}


def test_the_access_log_has_no_search_words(env, caplog, chat):
    env.w.upload([note("n1", SECRET)])
    env.project()
    caplog.set_level(logging.INFO)
    with serving(env.http.app) as url:
        for path in ("/v1/search", "/v1/memory/facts"):
            assert httpx.get(url + path, params={"q": SECRET}, headers=chat).status_code == 200
    assert clean(logged(caplog)) and '"GET /v1/search HTTP/1.1" 200' in caplog.text


def test_an_error_in_the_api_is_logged_without_its_words(env, caplog, monkeypatch, chat):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(query, "search", boom)
    monkeypatch.setattr(query, "status", boom)
    with serving(env.http.app) as url:
        r = httpx.get(url + "/v1/search", params={"q": SECRET}, headers=chat)
        assert r.status_code == 500 and SECRET not in r.text
        assert httpx.get(url + "/v1/status", headers=chat).status_code == 500
    assert clean(logged(caplog)) and "GET /v1/search" in caplog.text and "RuntimeError（test_logs.py:" in caplog.text


@pytest.mark.parametrize("where", ["ask", "next_turn"])
def test_an_answer_that_fails_is_logged_without_its_words(env, caplog, monkeypatch, chat, where):
    """模型答的不能用（错误里带着它的原话）、连轮次都没定下来：流的最后一行说出错，日志里只有类型和行号。"""
    caplog.set_level(logging.INFO)

    def bad(*_a, **_k):
        raise BadAnswer(f"回答不是 JSON：{SECRET}")
        yield
    monkeypatch.setattr(gateway.Gateway, "ask", bad) if where == "ask" else monkeypatch.setattr(gateway, "next_turn", boom)
    with serving(env.http.app) as url:
        r = httpx.post(url + "/v1/gateway/ask", json={"text": "编的"}, headers=chat)
    last = r.json()
    assert last["type"] == "error" and last["turn"] == (1 if where == "ask" else None)
    assert clean(logged(caplog)) and ("BadAnswer（" if where == "ask" else "RuntimeError（") in caplog.text


def test_the_entrance_logs_errors_without_their_words(lh, caplog, capfd, monkeypatch):      # noqa: F811
    """验签的时候数据库出错、事件循环里的回调出错、后台线程出错：都只写类型和行号。"""
    caplog.set_level(logging.INFO)
    c = lh.client()
    with monkeypatch.context() as m:
        m.setattr(lh.app, "_known", boom)
        with pytest.raises(OuterError) as e:
            c.hello()
        assert e.value.status == 503
    lh.app.loop.call_soon_threadsafe(boom, SECRET)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)      # create_app 换掉它，测完换回来
    server.create_app()
    t = threading.Thread(target=boom, name="编的线程")
    t.start()
    t.join()
    c.hello()
    out = capfd.readouterr()
    text = logged(caplog) + out.out + out.err
    assert clean(text) and text.count("RuntimeError（test_logs.py:") >= 3


def test_the_tools_for_the_model_do_not_write_search_words(env, tmp_path):
    """给本机 Qwen Code 的 MCP 工具：真的起一个进程，它的标准错误里没有检索的词。"""
    env.w.upload([note("n1", SECRET)])
    env.project()

    async def ask(url: str) -> str:
        params = StdioServerParameters(command=sys.executable, args=["-m", "local_helper.mcp_server"], env={
            **os.environ, "LOCAL_HELPER_URL": url, "LOCAL_HELPER_READ_TOKEN": env.r.headers["Authorization"].split()[1]})
        with open(tmp_path / "err", "w") as err:
            async with stdio_client(params, errlog=err) as (r, w), ClientSession(r, w) as c:
                await c.initialize()
                return str(await c.call_tool("search", {"q": SECRET}))
    with serving(env.http.app) as url:
        assert SECRET in anyio.run(ask, url)
    assert clean((tmp_path / "err").read_text())
