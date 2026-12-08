"""local-helper embed-check：正式换上一个向量模型之前，先看看它通不通、几维、找得准不准、有多快。"""

from __future__ import annotations

import time
from typing import Callable

import psycopg

from .embedder import Embedder, EmbedderError

SAMPLE_DOCS = [
    "机票确认：伦敦希思罗 → 北京首都，国航 CA938，2027 年 1 月 15 日 19:40 起飞，电子客票号 999-2468013579。",
    "Your reservation at the Peninsula Beijing is confirmed: check-in Jan 16, check-out Jan 20, 2027.",
    "周末去爬山，记得带水、雨衣和充电宝。",
    "报税截止日期是一月底，要准备工资单、银行流水和捐款收据。",
]
# (问题, 应该找到第几段)。问题和答案故意不用同样的词，有的还跨中英文。
SAMPLE_QUERIES = [
    ("我回国的航班是哪天", 0),
    ("where am I staying in Beijing", 1),
    ("tax deadline", 3),
    ("hiking plan this weekend", 2),
]


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} 秒"
    if seconds < 90 * 60:
        return f"{seconds / 60:.0f} 分钟"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f} 小时"
    return f"{seconds / 86400:.1f} 天"


def text_in_store(dsn: str) -> int | None:
    """库里可检索的文字一共多少个字（全文检索存储里的）。连不上数据库返回 None。"""
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            return int(conn.execute("SELECT COALESCE(sum(length(body)), 0) FROM search_docs").fetchone()[0])
    except psycopg.Error:
        return None


def run(e: Embedder, *, samples: int = 64, total_chars: int | None = None,
        out: Callable[[str], None] = print) -> int:
    """返回 0：一切正常；1：接不上或配置不对；2：接上了，但小测验没全对。"""
    out(f"地址：{e.url}")
    out(f"模型：{e.model}")
    try:
        native, dim = e.native_dim, e.dim
    except EmbedderError as err:
        out(f"✗ {err}")
        return 1
    out(f"维度：模型原本 {native} 维，库里存 {dim} 维" + ("（只留前面的数，再缩放到长度 1）" if dim < native else ""))
    out(f"向量空间：{e.space}")
    out(f"查询前缀：{e.query_prefix!r}")
    out(f"文档前缀：{e.doc_prefix!r}")

    try:
        docs = e.embed_documents(SAMPLE_DOCS)
        right = 0
        out("小测验（4 段文字，4 个问题，看每个问题最像哪段）：")
        for q, want in SAMPLE_QUERIES:
            qv = e.embed_query(q)
            sims = [_dot(qv, d) for d in docs]
            got = max(range(len(sims)), key=sims.__getitem__)
            right += got == want
            out(f"  {'✓' if got == want else '✗'} 「{q}」→ 第 {got + 1} 段（相似度 {sims[got]:.3f}）"
                f"：{SAMPLE_DOCS[got][:28]}…")
        out(f"  答对 {right}/{len(SAMPLE_QUERIES)}")

        base = "".join(SAMPLE_DOCS)
        texts = [(f"[{i}] " + base * (e.chunk_chars // len(base) + 1))[: e.chunk_chars] for i in range(samples)]
        t0 = time.perf_counter()
        e.embed_documents(texts)
        secs = max(time.perf_counter() - t0, 1e-6)
    except EmbedderError as err:
        out(f"✗ {err}")
        return 1
    chars_per_sec = samples * e.chunk_chars / secs
    out(f"速度：{samples} 段、每段 {e.chunk_chars} 字，用了 {secs:.1f} 秒 → 每秒约 {samples / secs:.1f} 段、"
        f"{chars_per_sec:,.0f} 字")

    if total_chars is not None:
        # 相邻两段有重叠，重叠的部分会算两次
        work = total_chars * e.chunk_chars / (e.chunk_chars - e.chunk_overlap)
        out(f"库里现有可检索的文字约 {total_chars:,} 字；用这个模型从头算一遍约需 {_duration(work / chars_per_sec)}"
            "（以后每天新增的很少，几乎不花时间）")
    return 0 if right == len(SAMPLE_QUERIES) else 2
