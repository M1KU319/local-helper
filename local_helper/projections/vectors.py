"""向量投影器：把文字切成小段，算出向量，写进 chunks。

向量模型可以是 OpenAI，也可以是本地跑的（Ollama、vLLM、LM Studio……），见 docs/local-embedding.md。
没配向量模型时这个投影器不运行，位置停在 0；配上之后它会从日志开头把以前的记录全部补齐。

换了模型、维度、文档前缀或切段长度，这个投影器的指纹就变了：它会清空 chunks，
把向量列改成新的维度，重建索引，再从头补齐。
算过的向量按“文字指纹 + 向量空间”缓存在 embed_cache：重放、换回用过的模型时不用重算。
问模型在事务外面（fetch）：事务里只查缓存，差向量就整批回滚、问来再做（projections.run_projector）。问来的先放在内存里，和用到它的那几行
在同一个事务里写进缓存：问的时候字被删了、变了，重做的那一遍就用不到它，不会留在缓存里。
有一段字模型算不出来（太长、算它就出错）：只有这一段没有向量，chunks 里照样有它一行（refused 是原因，embedding 为空），
同一批、同一个 10 分钟、同一篇的别的段照样有；错记在它那条记录上（projection_errors，照 chunks 里的 refused 算）。
要再试：`local-helper replay vectors`，算过的都在缓存里。
每次删除（erase.py 的删除记录）以后，缓存里没有任何片段在用的向量（各个向量空间的）全部删掉：向量也带着字的意思，
删掉的字不能留在缓存里（被删的那几段，erase.py 当场就清了）；以前重切留下的旧片段的向量也就一起清了。
追上总账再清（state 里的 purge 记着要清）：从头重放时半路遇到删除记录，后面的记录还没轮到，它们的向量还没有片段在用，清了又要全部重算。
一批记录的所有小段攒在一起送给模型，本地显卡一次多算一些更快。
屏幕帧（screen.frame）不一帧一帧算，按片段算（kind 写 screen.segment，见 screen.py）；
片段写好了看图描述的，描述另成一条（kind 写 screen.description，见 describe.py）；
每小时、每天的总结各成一条（kind 写 screen.hour、screen.day，见 summary.py）。
口述备忘（voice.memo）转出的文字另成一条（kind 写 voice.transcript，见 voice.py），和全文一样按开始录的那 10 分钟重算。
Screenpipe 解析出的消息（screen.message）同一句话只算一次（screen.message_doc）；屏幕来源的其余种类不算（screen.indexed）。
办事（./do）的记录一件事一篇（kind 写 errand.doc，见 errand.py）。

只做获准给这个向量模型的来源（authorization.py，看模型真正在哪台机器上）：别的来源没有 chunks，字也不送过去。总结看它用到的每一个来源。
授权变了，指纹跟着变（policy）：清空重放，不再获准的那些连同缓存一起清掉；问的时候变的，下一个请求以前就停，分开再送的、固定的话也一样（fetch）。
没有一个来源获准给它（地址背后是哪里没声明的也是）：不联系它，连几维也不问（fingerprint）。chunks 空着，位置照样往前走，不算出错；获准了，指纹变，从头补齐。
"""

from __future__ import annotations

from datetime import datetime

from psycopg import Connection, Cursor

from .. import authorization
from ..embedder import EmbedderError, vector_literal
from ..ingest import sha256_hex
from ..textview import text_of
from . import Ctx, Projector, RetryLater, describe, errand, screen, summary, voice
from .search import BUCKET_DOCS

MAX_CHUNKS_PER_RECORD = 200
CHUNKER = "v2"  # 切段的写法改了就改这个，让指纹变化、自动重建
REFUSED = "算不出向量："   # projection_errors 里这样开头的，照 chunks.refused 算（_note_refused）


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


class _Changed(Exception):
    """问的时候授权变了，或者地址背后换了地方：停下，照新的从头来。"""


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
        self._purge = False                  # 这一批里有删除记录：追上总账以后清掉没人用的缓存（committed）
        self._lacking: dict[str, str] = {}   # 缓存里没有、还没问的：文字指纹 → 字
        self._rules: tuple[authorization.Rules, str] | None = None   # 这一轮照着的授权，和向量模型真正在哪儿（policy）
        self._got: dict[tuple[str, str], str | EmbedderError] = {}   # 问来还没写进库的：（向量空间，文字指纹）→ 向量，或算不出来的原因

    def enabled(self, ctx: Ctx) -> bool:
        return ctx.embedder is not None

    def fingerprint(self, ctx: Ctx) -> str:
        e = ctx.embedder
        assert e is not None
        space = ""               # 没有获准的：还没有向量空间
        if self._used():
            try:
                space = e.space  # 第一次会问一下模型有几维
            except EmbedderError as err:
                raise RetryLater(str(err)) from err
        return f"{space}|chunks={e.chunk_chars}/{e.chunk_overlap}/{CHUNKER}|screen={screen.SEGMENTER}"

    def policy(self, conn: Connection, ctx: Ctx) -> str:
        assert ctx.embedder is not None
        with conn.transaction():
            rules = authorization.load(conn)
        self._rules = rules, rules.destination(ctx.embedder.url)
        return f"|may={rules.policy(self._rules[1])}"

    def _used(self) -> bool:
        """这一轮照着的授权里，有没有来源获准给这个向量模型。没有：一个请求都不发。"""
        assert self._rules is not None
        rules, at = self._rules
        return rules.used(at)

    def reset(self, cur: Cursor, ctx: Ctx) -> None:
        assert ctx.embedder is not None
        self._got = {}           # 问到一半断了留着的，是照以前的授权问来的
        cur.execute("TRUNCATE chunks")
        if self._used():         # 没有获准的，不知道几维：列和索引先不动，获准了指纹会变，再到这里改
            dim = int(ctx.embedder.dim)  # fingerprint() 刚问过，这里不再联网
            cur.execute("DROP INDEX IF EXISTS chunks_hnsw")
            cur.execute("DROP VIEW public_visible.chunks")         # 有视图读着这一列，改不了它的维度（sql/036）
            cur.execute(f"ALTER TABLE chunks ALTER COLUMN embedding TYPE vector({dim})")
            cur.execute("SELECT scope_chunks()")
            cur.execute("CREATE INDEX chunks_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)")
        cur.execute("UPDATE projections SET state = coalesce(state, '{}') || '{\"purge\": true}' WHERE name = %s", (self.name,))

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
        assert e is not None and self._rules is not None
        rules, at = self._rules
        if any(rules.analyzing(s, at) for s in head.get("sources") or [head["source_id"]]):
            return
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
            for d in errand.indexed(cur, self.name, ids):
                self._add(ctx, *d)
        said, heads = self._said.take(cur)
        for source_id, key in said:
            self._pending.pop((source_id, screen.MESSAGE, key), None)
            cur.execute("DELETE FROM chunks WHERE source_id = %s AND kind = %s AND ext_id = %s", (source_id, screen.MESSAGE, key))
        for h in heads:
            self._add(ctx, *screen.message_doc(h))
        self._write(cur, ctx)
        if self._purge:          # 和这一批一起提交：停在半路，重启以后照样记得
            cur.execute("UPDATE projections SET state = coalesce(state, '{}') || '{\"purge\": true}' WHERE name = %s", (self.name,))
            self._purge = False
        self._note_refused(cur)

    def lacking(self) -> dict:
        out, self._lacking = self._lacking, {}
        return out

    def fetch(self, conn: Connection, ctx: Ctx, lacking: dict) -> None:
        assert ctx.embedder is not None and self._rules is not None
        rules, at = self._rules
        url, started = ctx.embedder.url, rules.policy(at)

        def check() -> None:
            with conn.transaction():
                now = authorization.load(conn)
            if (now.destination(url), now.policy(at)) != (at, started):
                raise _Changed
        try:                         # 半路断了，问来的留在 _got 里，下一次只问还差的
            for s, v in zip(lacking, ctx.embedder.embed_each(list(lacking.values()), check)):
                self._got[ctx.embedder.space, s] = v if isinstance(v, EmbedderError) else vector_literal(v)
            check()                  # 最后一个请求途中变的
        except _Changed:
            self._got = {}
        except EmbedderError as err:
            raise RetryLater(str(err)) from err

    def committed(self, conn: Connection, ctx: Ctx) -> None:
        self._got = {}
        with conn.transaction():
            if conn.execute("UPDATE projections SET state = state - 'purge' WHERE name = %s AND state ? 'purge'"
                            " AND cursor_seq >= (SELECT max(seq) FROM records)", (self.name,)).rowcount:
                conn.execute("DELETE FROM embed_cache e WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.text_sha256 = e.text_sha256)")

    def _note_refused(self, cur: Cursor) -> None:
        """projection_errors 里算不出向量的那些，照 chunks 里现在的 refused 对齐：段没了、算出来了，错跟着没；几篇同在一条记录上的，还有一篇有就留着。"""
        cur.execute("DELETE FROM projection_errors e WHERE e.name = %s AND starts_with(e.error, %s)"
                    " AND NOT EXISTS (SELECT 1 FROM chunks c WHERE c.record_seq = e.record_seq AND c.refused IS NOT NULL)", (self.name, REFUSED))
        cur.execute("INSERT INTO projection_errors AS e (name, record_seq, error)"
                    " SELECT %s, record_seq, %s || min(refused) FROM chunks WHERE refused IS NOT NULL GROUP BY record_seq"
                    " ON CONFLICT (name, record_seq) DO UPDATE SET error = EXCLUDED.error, at = now() WHERE e.error <> EXCLUDED.error",
                    (self.name, REFUSED))

    def _write(self, cur: Cursor, ctx: Ctx) -> None:
        if not self._pending:
            return
        assert ctx.embedder is not None
        items, self._pending = list(self._pending.values()), {}
        space = ctx.embedder.space

        by_sha: dict[str, str] = {}
        for _, texts in items:
            for t in texts:
                by_sha.setdefault(sha256_hex(t.encode("utf-8")), t)
        cached = {r["text_sha256"]: r["v"] for r in cur.execute(
            "SELECT text_sha256, embedding::text AS v FROM embed_cache"
            " WHERE space = %s AND text_sha256 = ANY(%s)", (space, list(by_sha)))}
        got = {s: self._got[space, s] for s in by_sha if s not in cached and (space, s) in self._got}
        lacking = {s: t for s, t in by_sha.items() if s not in cached and s not in got}
        if lacking:
            self._lacking.update(lacking)
            return           # 这一批不算了，问来再做
        refused = {s: str(v) for s, v in got.items() if isinstance(v, EmbedderError)}
        cached.update((s, v) for s, v in got.items() if s not in refused)
        cur.executemany("INSERT INTO embed_cache (text_sha256, space, embedding) VALUES (%s, %s, %s::vector)",
                        [(s, space, cached[s]) for s in got if s not in refused])

        rows = []
        for head, texts in items:
            for i, t in enumerate(texts):
                s = sha256_hex(t.encode("utf-8"))
                rows.append((head["source_id"], head["kind"], head["ext_id"], head["seq"], i,
                             head["t_event"], t, s, space, cached.get(s), refused.get(s)))
        cur.executemany(
            "INSERT INTO chunks (source_id, kind, ext_id, record_seq, ordinal, t_event, text,"
            " text_sha256, space, embedding, refused) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)", rows)

    def discard(self) -> None:
        self._pending = {}
        self._buckets.clear()
        self._errands.take()
        self._said.clear()
        self._purge = False

    def touch(self, source_id: str, bucket: datetime) -> None:
        self._buckets.add_bucket(source_id, bucket)
