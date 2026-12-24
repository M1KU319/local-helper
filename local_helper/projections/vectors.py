"""向量投影器：把文字切成小段，算出向量，写进 chunks。

向量模型可以是 OpenAI，也可以是本地跑的（Ollama、vLLM、LM Studio……），见 docs/local-embedding.md。
没配向量模型时这个投影器不运行，位置停在 0；配上之后它会从日志开头把以前的记录全部补齐。

换了模型、维度、文档前缀或切段长度，这个投影器的指纹就变了：它会清空 chunks，
把向量列改成新的维度，重建索引，再从头补齐。
算过的向量按“文字指纹 + 向量空间”缓存在 embed_cache：重放、换回用过的模型时不用重算。
每次删除（erase.py 的删除记录）以后，缓存里没有任何片段在用的向量（各个向量空间的）全部删掉：向量也带着字的意思，
删掉的字不能留在缓存里；以前重切留下的旧片段的向量也就一起清了。
一批记录的所有小段攒在一起送给模型，本地显卡一次多算一些更快。
屏幕帧（screen.frame）不一帧一帧算，按片段算（kind 写 screen.segment，见 screen.py）；
片段写好了看图描述的，描述另成一条（kind 写 screen.description，见 describe.py）；
每小时、每天的总结各成一条（kind 写 screen.hour、screen.day，见 summary.py）。
口述备忘（voice.memo）转出的文字另成一条（kind 写 voice.transcript，见 voice.py），和全文一样按开始录的那 10 分钟重算。
Screenpipe 解析出的消息（screen.message）同一句话只算一次（screen.message_doc）；屏幕来源的其余种类不算（screen.indexed）。
办事（./do）的记录一件事一篇（kind 写 errand.doc，见 errand.py）。
"""

from __future__ import annotations

from datetime import datetime

from psycopg import Cursor

from ..embedder import EmbedderError, vector_literal
from ..ingest import sha256_hex
from ..textview import text_of
from . import Ctx, Projector, RetryLater, describe, errand, screen, summary, voice
from .search import BUCKET_DOCS

MAX_CHUNKS_PER_RECORD = 200
CHUNKER = "v2"  # 切段的写法改了就改这个，让指纹变化、自动重建


def split_chunks(text: str, size: int = 800, overlap: int = 100) -> list[str]:
    text = text.strip()
    if not text:
        return []
    out, start = [], 0
    while len(out) < MAX_CHUNKS_PER_RECORD:
        out.append(text[start : start + size])
        if start + size >= len(text):
            break
        start += size - overlap
    return out


class VectorProjector(Projector):
    name = "vectors"
    version = 9              # 6：办的事一件一篇（errand.py）；7：那一篇里加上办完了没有；8：加上问 Gemini 的；9：重建时总结不再丢（summary.starts）
    tables = ("chunks",)
    batch_size = 100  # 调模型慢：一批少一点，模型中途断了，白算的也少

    def __init__(self) -> None:
        self._pending: dict[tuple, tuple[dict, list[str]]] = {}
        self._buckets = screen.Touched()     # 要重算的 10 分钟（同 search.py）
        self._errands = errand.Touched()     # 要重做的那几件事（同上）
        self._said = screen.Said()           # 要重新挑由哪条占着的那几句消息（同上）
        self._purge = False                  # 这一批里有删除记录：flush 最后清掉没人用的缓存

    def enabled(self, ctx: Ctx) -> bool:
        return ctx.embedder is not None

    def fingerprint(self, ctx: Ctx) -> str:
        e = ctx.embedder
        assert e is not None
        try:
            space = e.space  # 第一次会问一下模型有几维
        except EmbedderError as err:
            raise RetryLater(str(err)) from err
        return f"{space}|chunks={e.chunk_chars}/{e.chunk_overlap}/{CHUNKER}|screen={screen.SEGMENTER}"

    def reset(self, cur: Cursor, ctx: Ctx) -> None:
        assert ctx.embedder is not None
        dim = int(ctx.embedder.dim)  # fingerprint() 刚问过，这里不再联网
        cur.execute("DROP INDEX IF EXISTS chunks_hnsw")
        cur.execute("TRUNCATE chunks")
        cur.execute(f"ALTER TABLE chunks ALTER COLUMN embedding TYPE vector({dim})")
        cur.execute("CREATE INDEX chunks_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)")

    def wants(self, rec: dict) -> bool:
        return screen.indexed(rec)

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        if self._errands.add(rec):
            return
        if rec["kind"] == screen.FRAME:
            self._buckets.add_versions(cur, seqs)
            return
        if rec["kind"] == screen.MESSAGE:
            self._pending = {k: v for k, v in self._pending.items() if v[0]["seq"] not in seqs}
            cur.execute("DELETE FROM chunks WHERE kind = %s AND record_seq = ANY(%s)", (screen.MESSAGE, seqs))
            self._said.add_versions(cur, seqs)
            return
        if rec["kind"] == voice.MEMO:     # 转出的文字那一条在 flush 里跟着重算
            self._buckets.add_versions(cur, seqs)
        key = (rec["source_id"], rec["kind"], rec["ext_id"])
        self._pending.pop(key, None)
        cur.execute("DELETE FROM chunks WHERE source_id = %s AND kind = %s AND ext_id = %s", key)

    def erased(self) -> None:
        self._purge = True

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        if self._errands.add(head):
            return
        if head["kind"] == screen.FRAME:
            self._buckets.add(head)
            return
        if head["kind"] == voice.MEMO:
            self._buckets.add(head)
        if head["kind"] == screen.MESSAGE:
            doc = screen.message_doc(head)
            key = doc and (head["source_id"], screen.MESSAGE, doc[0]["ext_id"])
            if doc and key not in self._pending and not cur.execute(
                    "SELECT 1 FROM chunks WHERE source_id = %s AND kind = %s AND ext_id = %s LIMIT 1", key).fetchone():
                self._add(ctx, *doc)
            return
        tv = text_of(head, ctx.get_blob)
        if tv:
            self._add(ctx, head, *tv)

    def _add(self, ctx: Ctx, head: dict, title: str, body: str) -> None:
        e = ctx.embedder
        assert e is not None
        texts = split_chunks(f"{title}\n{body}" if title else body, e.chunk_chars, e.chunk_overlap)
        if texts:
            self._pending[(head["source_id"], head["kind"], head["ext_id"])] = (head, texts)

    def flush(self, cur: Cursor, ctx: Ctx | None = None) -> None:
        assert ctx is not None
        touched = self._buckets.take()
        for source_id, start in sorted({*touched, *summary.starts(cur, touched)}):
            cur.execute("DELETE FROM chunks WHERE source_id = %s AND kind = ANY(%s) AND t_event >= %s AND t_event < %s",
                        (source_id, BUCKET_DOCS, start, start + screen.BUCKET))
            segs = screen.segments(cur, source_id, start)
            docs = [s.doc() for s in segs] + describe.docs(cur, segs) + summary.docs(cur, source_id, start) + voice.docs(cur, source_id, start)
            cur.execute("DELETE FROM chunks WHERE source_id = %s AND kind = ANY(%s) AND ext_id = ANY(%s)",      # 同 search.py
                        (source_id, BUCKET_DOCS, [d[0]["ext_id"] for d in docs]))
            for d in docs:
                self._add(ctx, *d)
        if ids := self._errands.take():
            cur.execute("DELETE FROM chunks WHERE kind = %s AND ext_id = ANY(%s)", (errand.DOC, ids))
            for d in errand.docs(cur, ids):
                self._add(ctx, *d)
        said, heads = self._said.take(cur)
        for source_id, key in said:
            self._pending.pop((source_id, screen.MESSAGE, key), None)
            cur.execute("DELETE FROM chunks WHERE source_id = %s AND kind = %s AND ext_id = %s", (source_id, screen.MESSAGE, key))
        for h in heads:
            self._add(ctx, *screen.message_doc(h))
        self._embed(cur, ctx)
        if self._purge:
            cur.execute("DELETE FROM embed_cache e WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.text_sha256 = e.text_sha256)")
            self._purge = False

    def _embed(self, cur: Cursor, ctx: Ctx) -> None:
        if not self._pending:
            return
        assert ctx.embedder is not None
        e, items, self._pending = ctx.embedder, list(self._pending.values()), {}
        space = e.space

        by_sha: dict[str, str] = {}
        for _, texts in items:
            for t in texts:
                by_sha.setdefault(sha256_hex(t.encode("utf-8")), t)
        cached = {r["text_sha256"]: r["v"] for r in cur.execute(
            "SELECT text_sha256, embedding::text AS v FROM embed_cache"
            " WHERE space = %s AND text_sha256 = ANY(%s)", (space, list(by_sha)))}
        todo = [(s, t) for s, t in by_sha.items() if s not in cached]
        if todo:
            try:
                vecs = e.embed_documents([t for _, t in todo])
            except EmbedderError as err:
                if err.per_input:
                    raise  # 文字本身的问题：逐条重试，坏的那条记进 projection_errors
                raise RetryLater(str(err)) from err
            for (s, _), v in zip(todo, vecs):
                cached[s] = vector_literal(v)
            cur.executemany(
                "INSERT INTO embed_cache (text_sha256, space, embedding) VALUES (%s, %s, %s::vector)"
                " ON CONFLICT DO NOTHING", [(s, space, cached[s]) for s, _ in todo])

        rows = []
        for head, texts in items:
            for i, t in enumerate(texts):
                s = sha256_hex(t.encode("utf-8"))
                rows.append((head["source_id"], head["kind"], head["ext_id"], head["seq"], i,
                             head["t_event"], t, s, space, cached[s]))
        cur.executemany(
            "INSERT INTO chunks (source_id, kind, ext_id, record_seq, ordinal, t_event, text,"
            " text_sha256, space, embedding) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)", rows)

    def discard(self) -> None:
        self._pending = {}
        self._buckets.clear()
        self._errands.take()
        self._said.clear()
        self._purge = False

    def touch(self, source_id: str, bucket: datetime) -> None:
        self._buckets.add_bucket(source_id, bucket)
