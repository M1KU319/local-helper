"""向量模型：OpenAI 或本地模型（Ollama、vLLM……）都能接；换模型自动重建；模型断线时检索退回关键词。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest
import testdb
from conftest import DSN, email_record, frame, make_eml, note
from fastapi.testclient import TestClient
from late import Gate, Job, settled

from local_helper import auth, embedcheck, erase, query
from local_helper.api import create_app
from local_helper.client import Client
from local_helper.config import Settings
from local_helper.db import SQL_DIR, migrate
from local_helper.embedder import (EmbedderError, FakeEmbedder, OpenAICompatEmbedder, fake_vector,
                              make_embedder, vector_literal)
from local_helper.ingest import sha256_hex
from local_helper.projections import request_replay, run_all, run_projector, touch
from local_helper.projections.vectors import VectorProjector

QWEN_QUERY_PREFIX = "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:"


def unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def close(a: list[float], b: list[float], tol: float = 1e-5) -> bool:
    return len(a) == len(b) and all(abs(x - y) < tol for x, y in zip(a, b))


def stored_dim(env) -> int:
    return env.scalar("SELECT atttypmod FROM pg_attribute WHERE attrelid = 'chunks'::regclass"
                      " AND attname = 'embedding'")


def vectors_status(env) -> dict:
    return next(p for p in env.r.status()["projections"] if p["name"] == "vectors")


# ───────────── 配置 ─────────────

EMBED_ENV = ["OPENAI_API_KEY", "OPENAI_BASE_URL", "LOCAL_HELPER_EMBED_URL", "LOCAL_HELPER_EMBED_KEY",
             "LOCAL_HELPER_EMBED_MODEL", "LOCAL_HELPER_EMBED_DIM", "LOCAL_HELPER_EMBED_QUERY_PREFIX", "LOCAL_HELPER_EMBED_DOC_PREFIX"]


def test_settings_pick_the_vector_service(monkeypatch):
    for k in EMBED_ENV:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ValueError, match="LOCAL_HELPER_EMBED_URL"):   # 什么都没配：直接报错
        make_embedder(Settings.from_env())
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")             # 只配了 OpenAI 的密钥：也不接 OpenAI（要算的是原文）
    s = Settings.from_env()
    assert (s.embed_url, s.embed_key) == (None, None)
    with pytest.raises(ValueError, match="LOCAL_HELPER_EMBED_URL"):
        make_embedder(s)

    monkeypatch.setenv("LOCAL_HELPER_EMBED_URL", "http://127.0.0.1:11434/v1")   # 配了本地模型
    monkeypatch.setenv("LOCAL_HELPER_EMBED_MODEL", "qwen3-embedding:8b")
    monkeypatch.setenv("LOCAL_HELPER_EMBED_DIM", "1024")
    monkeypatch.setenv("LOCAL_HELPER_EMBED_QUERY_PREFIX", "Instruct: 找出相关的段落\\nQuery:")
    s = Settings.from_env()
    assert s.embed_url == "http://127.0.0.1:11434/v1"
    assert s.embed_key is None                                  # OpenAI 的密钥不会发给别的地址
    assert s.embed_dim == 1024 and s.embed_query_prefix == "Instruct: 找出相关的段落\nQuery:"
    assert s.embed_doc_prefix is None                           # 没设：按模型名套用已知写法
    e = make_embedder(s)
    assert e.wanted_dim == 1024 and e.query_prefix == "Instruct: 找出相关的段落\nQuery:" and e.doc_prefix == ""
    assert "authorization" not in {k.lower() for k in e._http.headers}


# ───────────── 和模型服务说话的格式 ─────────────

def fake_server(native_dim: int = 8, respond=None):
    """一个假的 OpenAI 兼容服务：记下收到的请求，故意把返回的顺序倒过来。"""
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append({"path": request.url.path, "auth": request.headers.get("authorization"), **body})
        if respond:
            return respond(request, body)
        data = [{"object": "embedding", "index": i, "embedding": fake_vector(t, native_dim)}
                for i, t in enumerate(body["input"])]
        return httpx.Response(200, json={"object": "list", "data": data[::-1], "model": body["model"]})

    return calls, httpx.MockTransport(handler)


def test_client_speaks_the_openai_format():
    calls, transport = fake_server(native_dim=8)
    e = OpenAICompatEmbedder("http://gpu-box:11434/v1/", "qwen3-embedding:8b", batch=2, dim=4,
                             transport=transport)
    assert e.url == "http://gpu-box:11434/v1"
    assert e.query_prefix == QWEN_QUERY_PREFIX and e.doc_prefix == ""   # Qwen3-Embedding 的写法

    vecs = e.embed_documents(["甲", "乙", "丙"])
    assert [c["input"] for c in calls] == [["甲", "乙"], ["丙"]]        # 每次最多送 batch 段
    assert {c["path"] for c in calls} == {"/v1/embeddings"} and calls[0]["model"] == "qwen3-embedding:8b"
    assert calls[0]["auth"] is None                                      # 没配密钥就不带
    assert e.native_dim == 8 and e.dim == 4 and e.space == "qwen3-embedding:8b@4"
    for text, v in zip(["甲", "乙", "丙"], vecs):                         # 顺序按 index 排回来
        assert close(v, unit(fake_vector(text, 8)[:4]))                  # 只留前 4 个数，长度缩回 1

    e.embed_query("机票")
    assert calls[-1]["input"] == [QWEN_QUERY_PREFIX + "机票"]            # 查询带任务说明

    calls, transport = fake_server()
    e = OpenAICompatEmbedder("https://api.openai.com/v1", "nomic-embed-text", api_key="sk-test",
                             transport=transport)
    e.embed_documents(["你好"])
    assert calls[0]["auth"] == "Bearer sk-test" and calls[0]["input"] == ["search_document: 你好"]
    assert e.space.startswith("nomic-embed-text@8+")                      # 文档前缀是向量空间的一部分

    calls, transport = fake_server()
    e = OpenAICompatEmbedder("http://x/v1", "qwen3-embedding:8b", query_prefix="", transport=transport)
    e.embed_query("机票")
    assert calls[-1]["input"] == ["机票"]                                 # 显式设成空：不加前缀


def test_client_errors_say_whose_problem_it_is():
    def down(request):
        raise httpx.ConnectError("Connection refused", request=request)

    e = OpenAICompatEmbedder("http://gpu-box:11434/v1", "m", transport=httpx.MockTransport(down))
    with pytest.raises(EmbedderError) as err:
        e.embed_documents(["甲"])
    assert not err.value.per_input and "连不上向量接口 http://gpu-box:11434/v1" in str(err.value)

    for status, per_input in [(400, True), (413, True), (404, False), (401, False), (503, False)]:
        _, transport = fake_server(respond=lambda r, b, s=status: httpx.Response(s, text="nope"))
        e = OpenAICompatEmbedder("http://x/v1", "m", transport=transport)
        with pytest.raises(EmbedderError) as err:
            e.embed_documents(["甲"])
        assert err.value.per_input is per_input, status
        assert str(status) in str(err.value) and "nope" not in str(err.value)       # 服务回的正文里可能有送去的字：不抄

    _, transport = fake_server(respond=lambda r, b: httpx.Response(200, text="<html>"))
    with pytest.raises(EmbedderError, match="看不懂"):
        OpenAICompatEmbedder("http://x/v1", "m", transport=transport).embed_documents(["甲"])

    # 维度：超过索引上限要明说怎么办；设得比模型原本的还大也不行
    _, transport = fake_server(native_dim=3000)
    with pytest.raises(EmbedderError, match="LOCAL_HELPER_EMBED_DIM"):
        _ = OpenAICompatEmbedder("http://x/v1", "m", transport=transport).dim
    _, transport = fake_server(native_dim=8)
    with pytest.raises(EmbedderError, match="原本只有 8 维"):
        _ = OpenAICompatEmbedder("http://x/v1", "m", dim=16, transport=transport).dim


def test_sleeping_model_machine_does_not_stall_searches():
    seen: list[dict] = []

    def hang(request):
        seen.append(request.extensions["timeout"])
        raise httpx.ConnectTimeout("timed out", request=request)

    e = OpenAICompatEmbedder("http://100.64.0.7:11434/v1", "m", transport=httpx.MockTransport(hang))
    with pytest.raises(EmbedderError, match="5 秒内没连上"):
        e.embed_query("机票")
    assert seen[-1]["connect"] == 5.0 and seen[-1]["read"] == 15.0   # 检索只等一小会儿
    # 刚连不上：30 秒内的检索不再去试，直接退回关键词
    with pytest.raises(EmbedderError, match="秒后再试"):
        e.embed_query("酒店")
    assert len(seen) == 1
    # 向量投影器不受这个限制（它有自己的重试节奏），而且等得更久
    with pytest.raises(EmbedderError):
        e.embed_documents(["甲"])
    assert len(seen) == 2 and seen[-1]["read"] == 120.0

    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)

    e = OpenAICompatEmbedder("http://x/v1", "m", transport=httpx.MockTransport(slow))
    with pytest.raises(EmbedderError, match="LOCAL_HELPER_EMBED_TIMEOUT"):
        e.embed_documents(["甲"])


# ───────────── 换模型 ─────────────

def test_switching_model_rebuilds_the_vector_store(env):
    text = "苹果手机发布会笔记：新的相机和电池"
    env.w.upload([note("n1", text), note("n2", "周末去爬山"), note("n3", "报税截止日期是一月底")])
    env.project()
    assert stored_dim(env) == 1536
    st = env.r.status()
    assert st["embedder"]["model"] == "fake-embedder" and st["embedder"]["space"] == "fake-embedder@1536"
    assert vectors_status(env)["fingerprint"].startswith("fake-embedder@1536|chunks=800/100/v2|screen=v1|may=")

    # 换成一个 64 维的模型：清空、改列的维度、重建索引、从头补齐
    small = FakeEmbedder("fake-small", native_dim=64)
    env.ctx.embedder = small
    env.project()
    assert stored_dim(env) == 64 and small.texts_embedded == 3
    assert env.scalar("SELECT string_agg(DISTINCT space, ',') FROM chunks") == "fake-small@64"
    r = env.r.get("/v1/search", q=text, mode="vector")
    assert r["results"][0]["ext_id"] == "n1"
    assert r["vector"] == {"status": "ok", "space": "fake-small@64", "behind": 0, "failed": 0}

    # 换成一个 3000 维的模型又没设维度：向量库原样不动，卡住的原因在状态里写清楚
    env.ctx.embedder = FakeEmbedder("fake-big", native_dim=3000)
    env.project()
    assert stored_dim(env) == 64
    assert "LOCAL_HELPER_EMBED_DIM" in vectors_status(env)["last_error"]
    r = env.r.get("/v1/search", q="发布会")
    assert r["results"][0]["ext_id"] == "n1" and r["results"][0]["matched"] == ["keyword"]
    assert r["vector"]["status"] == "unavailable" and "LOCAL_HELPER_EMBED_DIM" in r["vector"]["detail"]

    # 设了维度（只留前 1000 个数）就能用了
    env.ctx.embedder = FakeEmbedder("fake-big", native_dim=3000, dim=1000)
    env.project()
    assert stored_dim(env) == 1000 and vectors_status(env)["last_error"] is None
    assert env.r.get("/v1/search", q=text, mode="vector")["results"][0]["ext_id"] == "n1"

    # 换回最早的模型：向量都在缓存里，一段也不用重算
    before = env.embedder.texts_embedded
    env.ctx.embedder = env.embedder
    env.project()
    assert stored_dim(env) == 1536 and env.embedder.texts_embedded == before
    assert env.scalar("SELECT count(*) FROM chunks") == 3


def test_query_prefix_and_truncation_end_to_end(env):
    q3 = FakeEmbedder("qwen3-embedding:0.6b", native_dim=64, dim=32)
    env.ctx.embedder = q3
    env.w.upload([note("n1", "周末去爬山")])
    env.project()
    assert "周末去爬山" in q3.seen                          # 文档原样送去，不加前缀
    stored = json.loads(env.scalar("SELECT embedding::text FROM chunks WHERE ext_id = 'n1'"))
    assert close(stored, unit(fake_vector("周末去爬山", 64)[:32]))

    r = env.r.get("/v1/search", q="爬山", mode="vector")
    assert q3.seen[-1] == QWEN_QUERY_PREFIX + "爬山"        # 查询带上任务说明
    assert r["vector"]["space"] == "qwen3-embedding:0.6b@32" and r["results"][0]["ext_id"] == "n1"


# ───────────── 模型断线 ─────────────

class Flaky(FakeEmbedder):
    down = False

    def _raw_embed(self, texts):
        if self.down:
            raise EmbedderError("连不上向量接口 http://gpu-box:11434/v1：ConnectError")
        return super()._raw_embed(texts)


def test_model_offline_search_falls_back_and_vectors_catch_up_later(env):
    flaky = Flaky()
    env.ctx.embedder = flaky
    env.w.upload([note("n1", "苹果手机发布会笔记"), note("n2", "周末去爬山")])
    env.project()

    flaky.down = True   # 放模型的电脑关机了
    r = env.r.get("/v1/search", q="发布会")
    assert [h["ext_id"] for h in r["results"]] == ["n1"] and r["results"][0]["matched"] == ["keyword"]
    assert r["vector"]["status"] == "unavailable" and "连不上" in r["vector"]["detail"]
    r = env.r.get("/v1/search", q="发布会", mode="vector")
    assert r["results"] == [] and r["vector"]["status"] == "unavailable"

    env.w.upload([note("n3", "去机场接人")])
    env.project()       # 其他存储照常；向量投影器原地等着，原因写进状态
    assert env.scalar("SELECT count(*) FROM search_docs WHERE ext_id = 'n3'") == 1
    st = vectors_status(env)
    assert st["lag"] == 1 and "连不上" in st["last_error"]

    flaky.down = False  # 开机了：补上落下的，错误清掉
    env.project()
    st = vectors_status(env)
    assert st["lag"] == 0 and st["last_error"] is None
    assert env.scalar("SELECT count(*) FROM chunks") == 3


# ───────────── 有一段字算不出向量 ─────────────

def served(bad: dict[str, int] | None = None, down: list | None = None) -> tuple[OpenAICompatEmbedder, list]:
    """真的客户端，假的服务。bad：带这几个字的一批回这个状态码；down 不是空的：什么都回它的第一个状态码。返回（客户端，每次送了哪几段）。"""
    calls: list[list[str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        calls.append(texts)
        code = down[0] if down else next((c for w, c in (bad or {}).items() if any(w in t for t in texts)), None)
        if code:
            return httpx.Response(code, json={"error": {"message": "抄着送来的字：" + " ".join(texts)}})
        return httpx.Response(200, json={"data": [{"index": i, "embedding": fake_vector(t, 64)} for i, t in enumerate(texts)]})
    return OpenAICompatEmbedder("http://127.0.0.1:11434/v1", "m", transport=httpx.MockTransport(handle)), calls


def with_vectors(env, kind: str = "note") -> str | None:
    return env.scalar("SELECT string_agg(ext_id || ':' || ordinal, ',' ORDER BY ext_id, ordinal) FROM chunks WHERE kind = %s AND embedding IS NOT NULL", kind)


def errors(env) -> list:
    return env.scalar("SELECT coalesce(json_agg(json_build_array(record_seq, error) ORDER BY record_seq), '[]') FROM projection_errors WHERE name = 'vectors'")


@pytest.mark.parametrize("status", [400, 413, 422, 500])
def test_a_text_the_model_cannot_do_costs_only_itself(env, status):
    """一段字算不出向量（不收，或者算它就出错）：错记在它那条记录上，同一条记录的别的段、别的记录照样有向量，后面的照样往下走。"""
    env.ctx.embedder, calls = served({"坏字": status})
    long = "好" * 750 + "坏字" + "好" * 1300            # 三段，坏字在头一段的最后、第二段的开头以前
    env.w.upload([note("a", "甲"), note("b", long), note("c", "丙"), *(note(f"n{i}", f"笔记 {i}") for i in range(5))])
    env.project()
    assert with_vectors(env) == "a:0,b:2,c:0,n0:0,n1:0,n2:0,n3:0,n4:0"
    assert errors(env) == [[2, f"算不出向量：向量接口{'返回 500（型号 m）' if status == 500 else f'拒收了这段文字（{status}）'}"]]
    st = vectors_status(env)
    assert (st["lag"], st["errors"], st["last_error"]) == (0, 1, None)
    assert env.scalar("SELECT count(*) FROM embed_cache") == 8

    # 按意思找：没有向量的那一段不出来，别的照常；按关键词照样找得到它
    assert "b" in {h["ext_id"] for h in env.r.get("/v1/search", q="坏字", mode="keyword")["results"]}
    r = env.r.get("/v1/search", q="甲", mode="vector")
    assert r["vector"]["status"] == "ok" and {h["ext_id"] for h in r["results"]} == {"a", "b", "c", "n0", "n1", "n2", "n3", "n4"}

    # 这条改好了：错没了；模型收得下它了，从头重放就有向量，算过的不再算
    env.w.upload([{**note("b", "改好了"), "t_captured_ms": 4_000_000_000_000}])
    env.project()
    assert errors(env) == [] and with_vectors(env).startswith("a:0,b:0,c:0")


@pytest.mark.parametrize("status", [400, 413, 422, 500])
def test_a_service_that_fails_on_everything_is_down_not_the_texts(env, status):
    """服务什么都不收（坏了，换了参数）：不算在哪一段字上，原地等着；好了接着补，一条错都没有。"""
    down = [status]
    env.ctx.embedder, calls = served(down=down)
    env.ctx.embedder._native_dim = 64
    env.w.upload([note("a", "甲"), note("b", "乙")])
    env.project()
    st = vectors_status(env)
    assert st["lag"] == 2 and errors(env) == [] and st["last_error"].startswith("送一段固定的短话也不行") and str(status) in st["last_error"]
    assert "抄着" not in st["last_error"] and env.scalar("SELECT count(*) FROM chunks") == 0
    down.clear()
    env.project()
    assert with_vectors(env) == "a:0,b:0" and vectors_status(env)["last_error"] is None and errors(env) == []


def test_what_was_worked_out_is_kept_when_the_service_drops(env):
    """问到一半断了（一次）：前面几批算好的留着，下一次只问还差的。"""
    env.ctx.embedder, calls = served()
    env.ctx.embedder._native_dim, env.ctx.embedder.batch = 64, 4
    real, seen = env.ctx.embedder._raw_embed, []

    def third_fails(texts):
        seen.append(texts)
        if len(seen) == 3:
            raise EmbedderError("断了")
        return real(texts)
    env.ctx.embedder._raw_embed = third_fails
    env.w.upload([note(f"n{i:02d}", f"笔记 {i}") for i in range(20)])
    env.project()
    assert vectors_status(env)["last_error"] == "断了" and env.scalar("SELECT count(*) FROM chunks") == 0
    env.project()
    assert env.scalar("SELECT count(embedding) FROM chunks") == 20 and errors(env) == []
    asked = [t for c in calls for t in c]
    assert len(asked) == 20 and len(set(asked)) == 20                   # 头两批没有再算


class Waits:
    """假的向量服务：stuck(这一批) 是真的那一批等到头也没答完。waits：每一次等到头的那一批有几段；calls：每次送了几段。"""

    def __init__(self, env, stuck, batch: int = 64):
        self.stuck, self.waits, self.calls = stuck, [], []
        env.ctx.embedder = OpenAICompatEmbedder("http://127.0.0.1:11434/v1", "m", batch=batch, transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        self.calls.append(len(texts))
        if self.stuck(texts):
            self.waits.append(len(texts))
            raise httpx.ReadTimeout("慢", request=request)
        return httpx.Response(200, json={"data": [{"index": i, "embedding": fake_vector(t, 64)} for i, t in enumerate(texts)]})

    def rounds(self, env, n: int) -> list[int]:
        """投影器跑 n 轮（每一轮之间别的投影器接着跑）。返回每一轮等到头几次。"""
        out = []
        for _ in range(n):
            before = len(self.waits)
            env.project()
            out.append(len(self.waits) - before)
        return out


def test_one_text_that_never_ends_costs_one_wait_at_a_time(env):
    """有一段怎么也算不完：一轮最多等一次到头，别的投影器不陪着等；三轮以后只有那一段没有向量，别的都有，后面的照样往下走。"""
    w = Waits(env, lambda texts: any("笔记 7 " in t for t in texts))
    env.w.upload([note(f"n{i:02d}", f"笔记 {i} 的字") for i in range(64)])
    assert w.rounds(env, 4) == [1, 1, 1, 0] and w.waits == [64, 1, 1]
    st = vectors_status(env)
    assert (st["lag"], st["last_error"], st["errors"]) == (0, None, 1) and env.scalar("SELECT count(embedding) FROM chunks") == 63
    assert [seq for seq, _ in errors(env)] == [8] and "超时" in errors(env)[0][1]
    env.w.upload([note("later", "后来的一条")])
    assert w.rounds(env, 1) == [0] and env.scalar("SELECT count(embedding) FROM chunks") == 64


def test_too_many_at_once_are_asked_one_by_one(env):
    """一次送太多才算不完：下一轮一段一段地问，都有向量，一条错都没有。"""
    w = Waits(env, lambda texts: len(texts) > 4, batch=8)
    env.w.upload([note(f"n{i:02d}", f"笔记 {i}") for i in range(8)])
    assert w.rounds(env, 2) == [1, 0] and w.waits == [8]
    assert env.scalar("SELECT count(embedding) FROM chunks") == 8 and errors(env) == [] and vectors_status(env)["last_error"] is None


def test_a_slow_service_is_not_the_texts(env):
    """服务慢得只有短话答得完（内存不够、在换页）：不算在哪一段字上，一轮等一次，原地等着；好了自己补齐，一条错都没有。"""
    slow = [True]
    w = Waits(env, lambda texts: slow[0] and any(len(t) > 100 for t in texts))
    env.w.upload([note(f"n{i:02d}", f"笔记 {i} " + "长" * 300) for i in range(64)])
    assert w.rounds(env, 8) == [1] * 8
    st = vectors_status(env)
    assert st["lag"] == 64 and errors(env) == [] and "超时" in st["last_error"] and "一样长" in st["last_error"]
    slow[0] = False
    assert w.rounds(env, 1) == [0]
    assert env.scalar("SELECT count(embedding) FROM chunks") == 64 and errors(env) == [] and vectors_status(env)["last_error"] is None


@pytest.mark.parametrize("how", [{"unsure": True}, {"per_input": True}])
def test_one_failure_of_the_service_is_not_the_texts(env, how):
    """服务刚好没了一下（一次），马上又好了：再送一次，不算在这段字上。"""
    env.ctx.embedder, calls = served()
    env.ctx.embedder._native_dim = 64
    real, failed = env.ctx.embedder._raw_embed, []

    def once(texts):
        if "甲" in texts and not failed:
            failed.append(1)
            raise EmbedderError("刚好没了一下", **how)
        return real(texts)
    env.ctx.embedder._raw_embed = once
    env.w.upload([note("a", "甲")])
    env.project()
    assert with_vectors(env) == "a:0" and errors(env) == [] and calls == [["维度探测 dimension probe"], ["甲"]]


def test_one_bad_text_costs_its_ten_minutes_nothing_else(env):
    """同一个 10 分钟里一段的字算不出向量：别的段照样有；错记在这一段的第一帧上。这一段变了、没有那句字了，错跟着没；和从头重放一样。"""
    env.ctx.embedder, _ = served({"坏字": 400})
    env.w.upload([frame("2026-12-08T13:01:00", "Safari", "a", "好的第一段"), frame("2026-12-08T13:03:00", "Notes", "b", "坏字"),
                  frame("2026-12-08T13:05:00", "Mail", "c", "好的第三段")])
    env.project()
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = 'screen.segment' AND embedding IS NOT NULL") == 2
    assert [seq for seq, _ in errors(env)] == [2]
    fixed = frame("2026-12-08T13:03:00", "Notes", "b", "改好了")
    env.w.upload([{**fixed, "t_captured_ms": 4_000_000_000_000}])
    env.project()
    assert errors(env) == [] and env.scalar("SELECT count(*) FROM chunks WHERE kind = 'screen.segment' AND embedding IS NOT NULL") == 3


def test_a_bad_description_does_not_stop_the_vectors(env):
    """要重算的 10 分钟里有一段字算不出向量（刚写好的描述）：后来的记录照样有向量，不会停在这里。"""
    env.ctx.embedder, _ = served({"坏字": 500})
    env.w.upload([frame("2026-12-08T13:01:00", "Safari", "a", "一段")])
    env.project()
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, what, details, entities, model, prompt, image_width,"
                     " image_seqs, took_ms) SELECT source_id, ext_id, frame_seqs, t_start, t_end, '看到坏字', '{}', '{}', 'm', 'p', 1, '{}', 1 FROM screen_segments")
        touch(conn, ["vectors"], "mac:screen", datetime(2026, 12, 8, 13, tzinfo=timezone.utc))
    env.w.upload([note("n1", "后来的笔记")])
    env.project()
    assert with_vectors(env) == "n1:0" and vectors_status(env)["lag"] == 0
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = 'screen.segment' AND embedding IS NOT NULL") == 1
    assert [seq for seq, _ in errors(env)] == [1]


# ───────────── 问模型不在事务里 ─────────────

def test_nothing_waits_for_the_vector_model(env):
    """向量还没算完：删除、收件都不等它。这时删掉的字，算出来的向量哪儿都不留；没删的照样有向量。"""
    gate = Gate()

    class Slow(FakeEmbedder):
        def _raw_embed(self, texts):
            if any("慢" in t for t in texts):
                gate()
            return super()._raw_embed(texts)
    env.ctx.embedder = Slow()
    env.w.upload([note("a", "慢的，要删", "2026-12-01T08:00:00"), note("b", "慢的，留着", "2026-12-02T08:00:00")])
    proj = Job(env.project)
    gate.reached()
    t = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    er = Job(lambda: erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(minutes=1), source="iphone:notes"), by="测试", screenpipe=None))
    assert settled(env, er)                           # 不在等锁：做完了
    er.done()
    env.w.upload([note("c", "新来的", "2026-12-03T08:00:00")])
    gate.go.set()
    proj.done()
    assert with_vectors(env) == "b:0,c:0"
    assert env.scalar("SELECT json_agg(text_sha256) FROM embed_cache WHERE text_sha256 = %s", sha256_hex("慢的，要删".encode())) is None
    assert env.scalar("SELECT count(*) FROM embed_cache") == 2


def test_a_replay_past_a_deletion_asks_the_model_for_nothing(env):
    """从头重放，半路有一条删除记录：它后面的记录用的还是缓存里的向量，一段都不重算。追上总账以后才清没有片段在用的；中间重启过也不忘。"""
    env.w.upload([note(f"n{i}", f"前 {i}", f"2026-12-0{i}T08:00:00") for i in range(1, 4)])
    env.project()
    t = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(minutes=1), source="iphone:notes"), by="测试", screenpipe=None)
    env.w.upload([note(f"m{i}", f"后 {i}", f"2026-12-1{i}T08:00:00") for i in range(6)])
    env.project()
    asked = env.embedder.texts_embedded
    unused = "SELECT count(*) FROM embed_cache e WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.text_sha256 = e.text_sha256)"
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO embed_cache (text_sha256, space, embedding) SELECT repeat('0', 64), space, embedding FROM embed_cache LIMIT 1")
        request_replay(conn, "vectors")
        while True:                                  # 每一批都像刚重启过：内存里什么都没有
            conn.commit()
            p = VectorProjector()
            n = run_projector(conn, env.ctx, p, 3)
            p.committed(conn, env.ctx)
            if n < 3:
                break
            assert conn.execute("SELECT count(*) AS n FROM embed_cache").fetchone()["n"] == 9      # 半路不清
    assert env.embedder.texts_embedded == asked and env.scalar(unused) == 0 and env.scalar("SELECT count(*) FROM embed_cache") == 8
    assert not env.scalar("SELECT state FROM projections WHERE name = 'vectors'")


def test_the_model_is_never_asked_inside_a_transaction(env):
    """连着收、换版本、从头重放：每次问模型的时候，投影器的连接都没开着事务。"""
    open_ = []

    class Watching(FakeEmbedder):
        def _raw_embed(self, texts):
            open_.append(env.scalar("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state LIKE 'idle in transaction%%'"))
            return super()._raw_embed(texts)
    env.ctx.embedder = Watching()
    env.w.upload([note("a", "甲"), frame("2026-12-08T13:01:00", "Safari", "a", "一段")])
    env.project()
    env.w.upload([{**note("a", "甲改"), "t_captured_ms": 4_000_000_000_000}])
    env.project()
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM embed_cache")
        request_replay(conn, "vectors")
    env.project()
    assert len(open_) == 3 and set(open_) == {0}


# ───────────── 试模型的命令 ─────────────

def test_embed_check_reports_dims_quiz_and_speed():
    lines: list[str] = []
    code = embedcheck.run(FakeEmbedder("qwen3-embedding:8b", native_dim=4096, dim=1024), samples=8,
                          total_chars=2_000_000, out=lines.append)
    text = "\n".join(lines)
    assert code in (0, 2)  # 假模型不懂意思，小测验对不对随缘
    assert "模型原本 4096 维，库里存 1024 维" in text and "向量空间：qwen3-embedding:8b@1024" in text
    assert "答对" in text and "速度：8 段" in text and "从头算一遍约需" in text

    class Down(FakeEmbedder):
        def _raw_embed(self, texts):
            raise EmbedderError("连不上向量接口 http://gpu-box:11434/v1")

    d = Down()
    d._native_dim = None
    lines = []
    assert embedcheck.run(d, out=lines.append) == 1 and "连不上" in lines[-1]


# ───────────── 从旧版升级 ─────────────

def test_upgrade_keeps_vectors_already_paid_for(tmp_path):
    """001 时代用 OpenAI 算过的向量，升级后改名留在缓存里，重建时不再付费。"""
    text = "周末去爬山"
    testdb.reset(DSN)
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("CREATE TABLE schema_migrations (version int PRIMARY KEY,"
                  " applied_at timestamptz NOT NULL DEFAULT now())")
        c.execute((SQL_DIR / "001_schema.sql").read_text(encoding="utf-8"))
        c.execute("INSERT INTO schema_migrations (version) VALUES (1)")
        c.execute("INSERT INTO embed_cache (text_sha256, model, embedding) VALUES (%s, %s, %s::vector)",
                  (sha256_hex(text.encode()), "text-embedding-3-small", vector_literal(fake_vector(text, 1536))))
    assert migrate(DSN) == [int(f.name[:3]) for f in sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))][1:]

    openai_like = FakeEmbedder("text-embedding-3-small")
    (tmp_path / "archive").mkdir()
    app = create_app(Settings(dsn=DSN, blob_dir=str(tmp_path / "archive"), diary_dir=str(tmp_path / "总结"), dictionary=str(tmp_path / "词典.md"),
                              about_me=str(tmp_path / "关于我.md"), habits=str(tmp_path / "我的习惯.md")), embedder=openai_like)
    with TestClient(app) as http:
        pool = app.state.pool
        with pool.connection() as conn, conn.transaction():
            token = auth.create_token(conn, auth.create_device(conn, "测试", "server"), ["write"])
        testdb.approve(DSN)
        Client(token=token, http=http).upload([note("n1", text)])
        run_all(pool, app.state.ctx)
        with pool.connection() as conn:
            row = conn.execute("SELECT space, vector_dims(embedding) AS d FROM chunks").fetchone()
    assert openai_like.texts_embedded == 0
    assert row == {"space": "text-embedding-3-small@1536", "d": 1536}


@pytest.mark.parametrize("mode, meaning", [("keyword", False), ("vector", False), ("keyword", True)])
def test_one_long_record_does_not_crowd_out_the_others(env, mode, meaning):
    """一篇几十万字的分成几百截，每一截都比别的几篇更对得上：别的几篇照样搜得到。weights 那一路（秘书网关用的）也一样。"""
    rec, blobs = email_record(env.w, make_eml("热泵", "热泵 热泵 热泵 补贴 " * 25_000), ext_id="长")
    env.w.upload([rec], blobs)
    env.w.upload([*(note(f"n{i}", f"第 {i} 篇顺口提了一句热泵，说的多半是别的：{'别的事 ' * 40}") for i in range(3))])
    env.project()
    if mode == "vector":            # 假的向量没有意思：把长的那篇挪到问题跟前
        with env.pool.connection() as conn:
            conn.execute("UPDATE chunks SET embedding = %s::vector WHERE ext_id = '长'", (vector_literal(env.embedder.embed_query("热泵")),))
            assert conn.execute("SELECT count(*) AS n FROM chunks WHERE ext_id = '长'").fetchone()["n"] > 100
    with env.pool.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM search_docs WHERE ext_id = '长'").fetchone()["n"] > 50
        got = query.search(conn, env.embedder, "热泵", mode=mode if not meaning else "keyword", limit=10, weights={"热泵": 1.0} if meaning else None)
    assert {r["ext_id"] for r in got["results"]} >= {"长", "n0", "n1", "n2"} and got["more"] is False


def test_a_narrow_filter_finds_what_is_far_away(env):
    """按意思搜时只要某一段时间里的：向量索引由近到远地走，走到上限还没走到它就停了。没凑够的把筛剩下的比一遍，不会说成没有。"""
    env.w.upload([note(f"n{i}", f"第 {i} 篇", t="2026-12-01T10:00:00") for i in range(300)] + [note("要的", "十月那一篇", t="2026-10-01T10:00:00")])
    env.project()
    with env.pool.connection() as conn:
        far = [-x for x in env.embedder.embed_query("问题")]
        conn.execute("UPDATE chunks SET embedding = %s::vector WHERE ext_id = '要的'", (vector_literal(far),))
        conn.execute("SET LOCAL hnsw.max_scan_tuples = 1")
        conn.execute("SET LOCAL enable_sort = off")             # 库小，不拦着它不走向量索引
        got = query.search(conn, env.embedder, "问题", mode="vector", t_to=datetime(2026, 11, 1, tzinfo=timezone.utc))
        assert [r["ext_id"] for r in got["results"]] == ["要的"] and got["vector"]["status"] == "ok"
        assert conn.execute("SHOW enable_indexscan").fetchone()["enable_indexscan"] == "on"
