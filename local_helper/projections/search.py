"""全文检索投影器：把有文字的记录切词后写进 search_docs。"""

from __future__ import annotations

from psycopg import Cursor

from .. import cjk
from ..textview import text_of
from . import Ctx, Projector


class SearchProjector(Projector):
    name = "search"
    version = 1
    tables = ("search_docs",)

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        cur.execute("DELETE FROM search_docs WHERE source_id = %s AND kind = %s AND ext_id = %s",
                    (rec["source_id"], rec["kind"], rec["ext_id"]))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        tv = text_of(head, ctx.get_blob)
        if not tv:
            return
        title, body = tv
        full = f"{title}\n{body}" if title else body
        for i, seg in enumerate(cjk.segments(full)):
            cur.execute(
                "INSERT INTO search_docs (source_id, kind, ext_id, seg, record_seq, t_event, title, body, tokens)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::tsvector)",
                (head["source_id"], head["kind"], head["ext_id"], i, head["seq"], head["t_event"],
                 title or None, seg, cjk.to_tsvector_literal(seg)),
            )
