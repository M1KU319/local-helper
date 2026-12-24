"""全文检索投影器：把有文字的记录切词后写进 search_docs。

屏幕帧（screen.frame）不一帧一帧建，按片段建（kind 写 screen.segment，见 screen.py）；
片段写好了看图描述的，描述另成一条（kind 写 screen.description，见 describe.py）；
每小时、每天的总结各成一条（kind 写 screen.hour、screen.day，见 summary.py），算在它起点所在的 10 分钟里。
口述备忘（voice.memo）转出的文字另成一条（kind 写 voice.transcript，见 voice.py），算在开始录的那 10 分钟里：
备忘本身来了、换了版本、被删，或者新转好一条、词典改了名字跟着变了，就把那 10 分钟重算。
标题是文字里听着像词典里名字的那几个名字（词典的写法，homophones.py）：按词典的写法搜也搜得到。向量不收标题。
Screenpipe 解析出的消息（screen.message）同一句话只建一次（screen.message_doc）；屏幕来源的其余种类不建（screen.indexed）。
办事（./do）的记录不一条一条建，一件事一篇（kind 写 errand.doc，见 errand.py）。
"""

from __future__ import annotations

from datetime import datetime

from psycopg import Cursor

from .. import cjk
from ..textview import text_of
from . import Ctx, Projector, describe, errand, screen, summary, voice

BUCKET_DOCS = [screen.SEGMENT, describe.DESCRIPTION, summary.HOUR, summary.DAY, voice.TRANSCRIPT]   # 按 10 分钟重算的几种


class SearchProjector(Projector):
    name = "search"
    version = 11             # 9：重建时总结不再丢（summary.starts）；10：改回旧值、删了又恢复的也收得到（总账的版本规则），邮件正文换了提取的写法（textview.py），分几组写的号码连起来也是一个词（cjk.py）；11：办的事那一篇加上它没问就做了的、它说的话
    tables = ("search_docs",)

    def __init__(self) -> None:
        self._buckets = screen.Touched()     # 要重算的 10 分钟：屏幕帧、口述备忘碰到的，新写好描述、总结、文字的
        self._errands = errand.Touched()     # 要重做的那几件事
        self._said = screen.Said()           # 要重新挑由哪条占着的那几句消息

    def fingerprint(self, ctx: Ctx) -> str:
        return f"screen={screen.SEGMENTER}"

    def wants(self, rec: dict) -> bool:
        return screen.indexed(rec)

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        if self._errands.add(rec):
            return
        if rec["kind"] == screen.FRAME:
            self._buckets.add_versions(cur, seqs)
            return
        if rec["kind"] == screen.MESSAGE:
            cur.execute("DELETE FROM search_docs WHERE kind = %s AND record_seq = ANY(%s)", (screen.MESSAGE, seqs))
            self._said.add_versions(cur, seqs)
            return
        if rec["kind"] == voice.MEMO:     # 转出的文字那一条在 flush 里跟着重算
            self._buckets.add_versions(cur, seqs)
        cur.execute("DELETE FROM search_docs WHERE source_id = %s AND kind = %s AND ext_id = %s",
                    (rec["source_id"], rec["kind"], rec["ext_id"]))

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
            if doc and not cur.execute("SELECT 1 FROM search_docs WHERE source_id = %s AND kind = %s AND ext_id = %s",
                                       (head["source_id"], screen.MESSAGE, doc[0]["ext_id"])).fetchone():
                self._insert(cur, *doc)
            return
        tv = text_of(head, ctx.get_blob)
        if tv:
            self._insert(cur, head, *tv)

    def flush(self, cur: Cursor, ctx: Ctx | None = None) -> None:
        touched = self._buckets.take()
        for source_id, start in sorted({*touched, *summary.starts(cur, touched)}):
            cur.execute("DELETE FROM search_docs WHERE source_id = %s AND kind = ANY(%s) AND t_event >= %s"
                        " AND t_event < %s", (source_id, BUCKET_DOCS, start, start + screen.BUCKET))
            segs = screen.segments(cur, source_id, start)
            docs = [s.doc() for s in segs] + describe.docs(cur, segs) + summary.docs(cur, source_id, start) + voice.docs(cur, source_id, start, True)
            # 时间改到这个 10 分钟里来的：原来那个 10 分钟里的先去掉（同 screen.py 的片段表）
            cur.execute("DELETE FROM search_docs WHERE source_id = %s AND kind = ANY(%s) AND ext_id = ANY(%s)",
                        (source_id, BUCKET_DOCS, [d[0]["ext_id"] for d in docs]))
            for d in docs:
                self._insert(cur, *d)
        if ids := self._errands.take():
            cur.execute("DELETE FROM search_docs WHERE kind = %s AND ext_id = ANY(%s)", (errand.DOC, ids))
            for d in errand.indexed(cur, self.name, ids):
                self._insert(cur, *d)
        said, heads = self._said.take(cur)
        for source_id, key in said:
            cur.execute("DELETE FROM search_docs WHERE source_id = %s AND kind = %s AND ext_id = %s", (source_id, screen.MESSAGE, key))
        for h in heads:
            self._insert(cur, *screen.message_doc(h))

    def discard(self) -> None:
        self._buckets.clear()
        self._errands.take()
        self._said.clear()

    def touch(self, source_id: str, bucket: datetime) -> None:
        self._buckets.add_bucket(source_id, bucket)

    def _insert(self, cur: Cursor, head: dict, title: str, body: str) -> None:
        full = f"{title}\n{body}" if title else body
        for i, seg in enumerate(cjk.segments(full)):
            cur.execute(
                "INSERT INTO search_docs (source_id, kind, ext_id, seg, record_seq, t_event, title, body, tokens)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::tsvector)",
                (head["source_id"], head["kind"], head["ext_id"], i, head["seq"], head["t_event"],
                 title or None, seg, cjk.to_tsvector_literal(seg)),
            )
