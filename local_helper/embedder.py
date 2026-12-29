"""把文字变成向量。

接任何兼容 OpenAI /v1/embeddings 的服务：OpenAI 本身，或者本地跑的 Ollama、vLLM、LM Studio、
llama.cpp、TEI。测试用一个不联网的假实现。

这里统一处理三件事：
  · 维度：第一次用时问一下模型，看它原本输出几个数。设了 LOCAL_HELPER_EMBED_DIM 就只留前 N 个，
    再把向量长度缩回 1。只对按 MRL 训练过的模型有效（Qwen3-Embedding、OpenAI text-embedding-3 等）。
  · 前缀：有的模型要求查询前面加一句任务说明（Qwen3-Embedding），有的要求查询和文档各加一个词（e5、nomic）。
  · 向量空间名（space）：模型@维度，有文档前缀时再加前缀的指纹。只有同一个空间里的向量才能互相比较。
"""

from __future__ import annotations

import hashlib
import math
import struct
import time
from collections.abc import Callable, Iterator

import httpx

from .config import Settings
from .db import vector_literal as vector_literal

# pgvector 的 HNSW 索引最多支持 2000 维的 vector
MAX_INDEX_DIM = 2000
CONNECT_TIMEOUT = 5.0        # 放模型的电脑关机时，连接可能一直挂着：最多等 5 秒
QUERY_TIMEOUT = 15.0         # 检索时算一个问题的向量，最多等 15 秒
QUERY_PAUSE = 30.0           # 检索时模型连不上：30 秒内不再试，后面的检索直接只按关键词找

PROBE = "维度探测 dimension probe"      # 一段算得出来的短话：问几维、分是字的事还是服务的事都用它

_TASK = "Given a web search query, retrieve relevant passages that answer the query"

# 模型名里含有这些字（不分大小写）时，默认用这些前缀：(查询前缀, 文档前缀)。
# 环境变量 LOCAL_HELPER_EMBED_QUERY_PREFIX / LOCAL_HELPER_EMBED_DOC_PREFIX 设了的话，以设的为准。
KNOWN_PREFIXES: list[tuple[str, str, str]] = [
    ("qwen3-embedding", f"Instruct: {_TASK}\nQuery:", ""),
    ("e5-large-instruct", f"Instruct: {_TASK}\nQuery: ", ""),
    ("e5-mistral", f"Instruct: {_TASK}\nQuery: ", ""),
    ("multilingual-e5", "query: ", "passage: "),
    ("nomic-embed-text", "search_query: ", "search_document: "),
    ("mxbai-embed-large", "Represent this sentence for searching relevant passages: ", ""),
]


def default_prefixes(model: str) -> tuple[str, str]:
    m = model.lower()
    for key, q, d in KNOWN_PREFIXES:
        if key in m:
            return q, d
    return "", ""


class EmbedderError(Exception):
    """向量接口出了问题。

    per_input=False：整个接口用不了（连不上、模型名不对、维度配置不对）。
                     向量投影器原地等着，检索退回关键词。
    per_input=True： 这批文字被拒了（400、413、422，比如太长）。
    unsure=True：    服务说自己出错了（500）：可能是这批文字的事，也可能是服务的事（坏了、换了参数，什么都不收），再送一段固定的短话才分得出（embed_each）。
    late=True：      连上了，等到头也没答完：一批太多、有一段它算不完，或者服务慢。等一次就是 LOCAL_HELPER_EMBED_TIMEOUT 那么久，
                     下一次再接着分是哪一种（embed_each）。
    话里不抄服务回的正文：里面可能有送去的字，写进状态、日志以后删不到。
    """

    def __init__(self, message: str, *, per_input: bool = False, unsure: bool = False, late: bool = False):
        super().__init__(message)
        self.per_input, self.unsure, self.late = per_input, unsure, late


class BaseEmbedder:
    """子类只需要实现 _raw_embed：把一批文字原样送给模型，拿回向量。"""

    url: str | None = None
    batch = 64          # 一次最多送几段

    def __init__(self, model: str, *, dim: int | None = None, query_prefix: str | None = None,
                 doc_prefix: str | None = None, chunk_chars: int = 800, chunk_overlap: int = 100):
        if not 0 <= chunk_overlap < chunk_chars:
            raise ValueError("切段设置不对：重叠的字数要小于每段的字数")
        q, d = default_prefixes(model)
        self.model = model
        self.wanted_dim = dim
        self.query_prefix = q if query_prefix is None else query_prefix
        self.doc_prefix = d if doc_prefix is None else doc_prefix
        self.chunk_chars = chunk_chars
        self.chunk_overlap = chunk_overlap
        self._native_dim: int | None = None
        self._query_pause_until = 0.0
        self._query_pause_reason = ""
        self._hung: dict[str, bool] = {}      # 等到头也没答完的那些段（embed_each 记着，下一次接着分）→ 是不是单独问的

    def _raw_embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    def _raw_query(self, texts: list[str]) -> list[list[float]]:
        """检索时用。子类可以让它等得短一些。"""
        return self._raw_embed(texts)

    @property
    def native_dim(self) -> int:
        """模型原本输出几个数。第一次用时问一下模型。"""
        if self._native_dim is None:
            vecs = self._raw_embed([self.doc_prefix + PROBE])
            if not vecs or not vecs[0]:
                raise EmbedderError("向量接口返回了空向量")
            self._native_dim = len(vecs[0])
        return self._native_dim

    @property
    def dim(self) -> int:
        """实际存进库里的维度。"""
        native = self.native_dim
        d = self.wanted_dim or native
        if d < 1 or d > native:
            raise EmbedderError(f"LOCAL_HELPER_EMBED_DIM={d} 不行：模型 {self.model} 原本只有 {native} 维")
        if d > MAX_INDEX_DIM:
            raise EmbedderError(
                f"模型 {self.model} 输出 {d} 维，超过向量索引的上限 {MAX_INDEX_DIM} 维。"
                f"请设 LOCAL_HELPER_EMBED_DIM（比如 1024 或 2000），只留前面的数。"
                f"这只对支持 MRL 的模型有效，比如 Qwen3-Embedding、OpenAI text-embedding-3")
        return d

    @property
    def space(self) -> str:
        s = f"{self.model}@{self.dim}"
        if self.doc_prefix:
            s += "+" + hashlib.sha256(self.doc_prefix.encode("utf-8")).hexdigest()[:8]
        return s

    def _shape(self, vecs: list[list[float]]) -> list[list[float]]:
        """截到设定的维度，再把长度缩回 1。"""
        if self._native_dim is None and vecs:
            self._native_dim = len(vecs[0])
        d, out = self.dim, []
        for v in vecs:
            if len(v) != self._native_dim:
                raise EmbedderError(f"模型这次返回 {len(v)} 维，之前是 {self._native_dim} 维")
            v = [float(x) for x in v[:d]]
            norm = math.sqrt(sum(x * x for x in v))
            out.append([x / norm for x in v] if norm > 0 else v)
        return out

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._shape(self._raw_embed([self.doc_prefix + t for t in texts]))

    def embed_each(self, texts: list[str], check: Callable[[], None]) -> Iterator[list[float] | EmbedderError]:
        """一段一段地算账，算好一批给一批：每段字的向量，算不出来的那一段是它的错。整个接口用不了：抛 EmbedderError，不算在哪一段上，
        已经给出去的照样有用。等到头也没答完的一批也抛出去，不在这里接着等（别的投影器在排队）：下一次这一批一段一段地问；单独问也等到头的，
        再下一次先送一段一样长的固定的话，那个答得完、它又等到头，才是它的错；那个也答不完，是服务慢，好了自己就补上。
        check：每一个请求发出以前都叫一次，分开再送的、固定的话也一样；它抛的错（不是 EmbedderError）照抛，后面的一个都不发。"""
        asked = set(texts)
        self._hung = {t: alone for t, alone in self._hung.items() if t in asked}
        for i in range(0, len(texts), self.batch):
            part = texts[i : i + self.batch]
            for some in [[t] for t in part] if any(t in self._hung for t in part) else [part]:
                yield from self._each(some, check)

    def _each(self, texts: list[str], check: Callable[[], None], again: bool = True) -> Iterator[list[float] | EmbedderError]:
        """一批里有一段不收、出错，整批都没有向量：对半分开再送，直到剩它自己。每次都先送那段固定的短话：它也不行，是服务的事。"""
        alone = len(texts) == 1
        hung = alone and self._hung.get(texts[0], False)          # 单独问过它一次，等到头了
        if hung:
            self._probe("和它一样长的固定的话", (PROBE * (len(texts[0]) // len(PROBE) + 1))[:len(texts[0])], check)
        check()
        try:
            got: list = self.embed_documents(texts)
        except EmbedderError as e:
            if e.late:
                if not hung:
                    self._hung |= dict.fromkeys(texts, alone)
                    raise
            elif not (e.per_input or e.unsure):
                raise
            else:
                self._probe("固定的短话", PROBE, check)
                if not alone:
                    half = len(texts) // 2
                    yield from self._each(texts[:half], check)
                    yield from self._each(texts[half:], check)
                    return
                if again:                               # 也可能是服务刚才没了、又起来了：再送一次
                    yield from self._each(texts, check, False)
                    return
            got = [e]
        yield from got

    def _probe(self, what: str, text: str, check: Callable[[], None]) -> None:
        """送一段算得出来的话（what：是什么样的）。它也不行，是服务的事，不算在哪一段上。"""
        check()
        try:
            self.embed_documents([text])
        except EmbedderError as down:
            raise EmbedderError(f"送一段{what}也不行：{down}") from down

    def embed_query(self, text: str) -> list[float]:
        """算一个问题的向量。模型刚连不上的话，QUERY_PAUSE 秒内直接报错，不让每次检索都干等。"""
        wait = self._query_pause_until - time.monotonic()
        if wait > 0:
            raise EmbedderError(f"{self._query_pause_reason}（{wait:.0f} 秒后再试）")
        try:
            return self._shape(self._raw_query([self.query_prefix + text]))[0]
        except EmbedderError as e:
            if not e.per_input:
                self._query_pause_until = time.monotonic() + QUERY_PAUSE
                self._query_pause_reason = str(e)
            raise

    def describe(self) -> dict:
        """给 /v1/status 看：不联网，不含密钥。"""
        out = {
            "url": self.url, "model": self.model,
            "dim_setting": self.wanted_dim, "native_dim": self._native_dim, "space": None,
            "query_prefix": self.query_prefix, "doc_prefix": self.doc_prefix,
            "chunk_chars": self.chunk_chars, "chunk_overlap": self.chunk_overlap,
        }
        if self._native_dim is not None:
            try:
                out["space"] = self.space
            except EmbedderError as e:
                out["problem"] = str(e)
        return out


# 类型标注用
Embedder = BaseEmbedder


class OpenAICompatEmbedder(BaseEmbedder):
    """接兼容 OpenAI /v1/embeddings 的服务。没有密钥时不带 Authorization 头。送的是原文：直连，不看系统的代理（trust_env=False）。"""

    def __init__(self, url: str, model: str, *, api_key: str | None = None, batch: int = 64,
                 timeout: float = 120.0, transport: httpx.BaseTransport | None = None, **kw):
        super().__init__(model, **kw)
        self.url = url.rstrip("/")
        self.batch = max(1, batch)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(base_url=self.url, headers=headers, transport=transport, trust_env=False,
                                  timeout=httpx.Timeout(timeout, connect=min(CONNECT_TIMEOUT, timeout)))
        self._query_timeout = httpx.Timeout(min(QUERY_TIMEOUT, timeout), connect=min(CONNECT_TIMEOUT, timeout))

    def _raw_embed(self, texts: list[str]) -> list[list[float]]:
        return self._post(texts, httpx.USE_CLIENT_DEFAULT)

    def _raw_query(self, texts: list[str]) -> list[list[float]]:
        return self._post(texts, self._query_timeout)

    def _post(self, texts: list[str], timeout) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch):
            part = texts[i : i + self.batch]
            try:
                r = self._http.post("/embeddings", json={"model": self.model, "input": part}, timeout=timeout)
            except httpx.ConnectTimeout as e:
                raise EmbedderError(f"连不上向量接口 {self.url}：{CONNECT_TIMEOUT:.0f} 秒内没连上，"
                                    "放模型的电脑可能关机或睡眠了") from e
            except httpx.TimeoutException as e:
                raise EmbedderError(f"向量接口 {self.url} 超时（{type(e).__name__}）：模型太忙或太慢。"
                                    "可以调大 LOCAL_HELPER_EMBED_TIMEOUT，或调小 LOCAL_HELPER_EMBED_BATCH", late=True) from e
            except httpx.HTTPError as e:  # 连接被拒、断开……
                raise EmbedderError(f"连不上向量接口 {self.url}：{type(e).__name__} {e}") from e
            if r.status_code in (400, 413, 422):
                raise EmbedderError(f"向量接口拒收了这段文字（{r.status_code}）", per_input=True)
            if r.status_code >= 400:
                raise EmbedderError(f"向量接口返回 {r.status_code}（型号 {self.model}）", unsure=r.status_code == 500)
            try:
                data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
                vecs = [d["embedding"] for d in data]
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                raise EmbedderError("向量接口返回的内容看不懂") from e
            if len(vecs) != len(part):
                raise EmbedderError(f"送了 {len(part)} 段，向量接口只返回了 {len(vecs)} 个向量")
            out.extend(vecs)
        return out


class FakeEmbedder(BaseEmbedder):
    """测试用：同样的文字永远得到同样的向量，不联网。不代表任何语义。"""

    def __init__(self, model: str = "fake-embedder", native_dim: int = 1536, **kw):
        super().__init__(model, **kw)
        self._native_dim = native_dim
        self.seen: list[str] = []      # 送进“模型”的原文（带前缀）
        self.texts_embedded = 0

    def _raw_embed(self, texts: list[str]) -> list[list[float]]:
        self.seen.extend(texts)
        self.texts_embedded += len(texts)
        return [fake_vector(t, self._native_dim) for t in texts]


def fake_vector(text: str, dim: int) -> list[float]:
    seed = hashlib.sha256(text.encode("utf-8")).digest()
    buf, counter = b"", 0
    while len(buf) < dim * 4:
        buf += hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        counter += 1
    vals = [x / 2**32 - 0.5 for x in struct.unpack(f">{dim}I", buf[: dim * 4])]
    norm = math.sqrt(sum(v * v for v in vals)) or 1.0
    return [v / norm for v in vals]


def make_embedder(s: Settings) -> Embedder:
    """没配 LOCAL_HELPER_EMBED_URL 就报错：要算向量的是原文，不退到任何云端服务。"""
    if not s.embed_url:
        raise ValueError("没配向量模型：在 .env 里设 LOCAL_HELPER_EMBED_URL（本机的 Ollama，见 docs/local-embedding.md）")
    return OpenAICompatEmbedder(
        s.embed_url, s.embed_model, api_key=s.embed_key, batch=s.embed_batch, timeout=s.embed_timeout,
        dim=s.embed_dim, query_prefix=s.embed_query_prefix, doc_prefix=s.embed_doc_prefix,
        chunk_chars=s.chunk_chars, chunk_overlap=s.chunk_overlap)
