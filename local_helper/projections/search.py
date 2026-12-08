"""全文检索投影器：把有文字的记录切词后写进 search_docs。

屏幕帧（screen.frame）不一帧一帧建，按片段建（kind 写 screen.segment，见 screen.py）。
"""

from __future__ import annotations

from psycopg import Cursor

from .. import cjk
from ..textview import text_of
from . import Ctx, Projector, screen


class SearchProjector(Projector):
    name = "search"
    version = 2
    tables = ("search_docs",)

    def __init__(self) -> None:
        self._screen = screen.Touched()

    def fingerprint(self, ctx: Ctx) -> str:
        return f"screen={screen.SEGMENTER}"

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        if rec["kind"] == screen.FRAME:
            self._screen.add_versions(cur, seqs)
            return
        cur.execute("DELETE FROM search_docs WHERE source_id = %s AND kind = %s AND ext_id = %s",
                    (rec["source_id"], rec["kind"], rec["ext_id"]))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        if head["kind"] == screen.FRAME:
            self._screen.add(head)
            return
        tv = text_of(head, ctx.get_blob)
        if tv:
            self._insert(cur, head, *tv)

    def flush(self, cur: Cursor, ctx: Ctx | None = None) -> None:
        for source_id, start in self._screen.take():
            cur.execute("DELETE FROM search_docs WHERE source_id = %s AND kind = %s AND t_event >= %s AND t_event < %s",
                        (source_id, screen.SEGMENT, start, start + screen.BUCKET))
            for s in screen.segments(cur, source_id, start):
                self._insert(cur, *s.doc())

    def discard(self) -> None:
        self._screen.clear()

    def _insert(self, cur: Cursor, head: dict, title: str, body: str) -> None:
        full = f"{title}\n{body}" if title else body
        for i, seg in enumerate(cjk.segments(full)):
            cur.execute(
                "INSERT INTO search_docs (source_id, kind, ext_id, seg, record_seq, t_event, title, body, tokens)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::tsvector)",
                (head["source_id"], head["kind"], head["ext_id"], i, head["seq"], head["t_event"],
                 title or None, seg, cjk.to_tsvector_literal(seg)),
            )
