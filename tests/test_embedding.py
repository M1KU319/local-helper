"""向量模型：OpenAI 或本地模型（Ollama、vLLM……）都能接；换模型自动重建；模型断线时检索退回关键词。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone

import httpx
import psycopg
import pytest
import testdb
from conftest import DSN, email_record, make_eml, note
from fastapi.testclient import TestClient

from local_helper import auth, embedcheck, query
from local_helper.api import create_app
from local_helper.client import Client
from local_helper.config import Settings
from local_helper.db import SQL_DIR, migrate
from local_helper.embedder import (EmbedderError, FakeEmbedder, OpenAICompatEmbedder, fake_vector,
                              make_embedder, vector_literal)
from local_helper.ingest import sha256_hex
from local_helper.projections import run_all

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
    assert vectors_status(env)["fingerprint"] == "fake-embedder@1536|chunks=800/100/v2|screen=v1"

    # 换成一个 64 维的模型：清空、改列的维度、重建索引、从头补齐
    small = FakeEmbedder("fake-small", native_dim=64)
    env.ctx.embedder = small
    env.project()
    assert stored_dim(env) == 64 and small.texts_embedded == 3
    assert env.scalar("SELECT string_agg(DISTINCT space, ',') FROM chunks") == "fake-small@64"
    r = env.r.get("/v1/search", q=text, mode="vector")
    assert r["results"][0]["ext_id"] == "n1"
    assert r["vector"] == {"status": "ok", "space": "fake-small@64", "behind": 0}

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


class Picky(FakeEmbedder):
    def _raw_embed(self, texts):
        if any("太长" in t for t in texts):
            raise EmbedderError("向量接口拒收了这批文字（400）：input too long", per_input=True)
        return super()._raw_embed(texts)


def test_text_the_model_rejects_only_skips_that_record(env):
    env.ctx.embedder = Picky()
    env.w.upload([note("good1", "甲"), note("bad", "这段太长"), note("good2", "丙")])
    env.project()
    assert env.scalar("SELECT string_agg(ext_id, ',' ORDER BY ext_id) FROM chunks") == "good1,good2"
    assert "拒收" in env.scalar("SELECT error FROM projection_errors WHERE name = 'vectors'")
    assert vectors_status(env)["lag"] == 0 and vectors_status(env)["errors"] == 1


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
