"""扫名字（docs/秘书后台.md「哪些名字是隐私」）：总账里每条带字的记录，后台让本地模型把里面的名字列出来，交给 secretary/names.py
判断、记进词典。这样资料里的名字第一次被查去回答问题以前就判过了，不靠那一刻本地模型把它列出来。

两部分：
  · 投影器（跟着总账走，不调模型）：一条记录的字切成行，去重后记进 name_lines（同一行字只存一份、只扫一次），
    这条记录有哪几行记进 name_texts。字和检索收的一样（search.py），模型写的描述、总结不扫（里面的名字来自屏幕上的字）：
      屏幕帧：窗口标题和屏幕上的字；解析出的消息：对话、谁、说了什么；口述备忘：转出的文字（voice.py 写好一条，touch 这个投影器）；
      办事：一件一篇（errand.py）；别的种类：textview.text_of（邮件、笔记、你发的消息、提醒……）。
      屏幕来源的其余种类（界面元素、界面事件、解析、对话标题、文档、MP4 段）不扫：检索不收，查不到它们，不会发出去。
    一条记录换了版本、被删（erase.py 当场删，见 forget）：它那一行删掉，别的记录里都没有的行连同列出的名字一起删。
    改了切法升版本号；改提示词（gateway.SCAN）、改一次给多少字，指纹就变：清空重放，全部重扫。换型号不重扫：扫过的留着，没扫的用新的。
  · 后台活（worker.py，看图描述、总结都没活时才做；模型空着才发，一次一个请求；没有东西会发出这台 Mac 时不做，行先留着，Settings.sends_out）：没扫过的行按最新见到的在前，凑够 CHARS 个字
    一次给本地模型，用发出前再看一遍的提示词（gateway.SCAN）列名字；程序再按尾巴认单位名（pseudonym 的 guessed）。
    列出的名字要真在这几行里，记在它所在的那几行上（names，[{"text", "type"}]；没有名字是空列表）。
    回答不能用：当场再问，一共 3 次；还不行，这几行记下原因（error），往下走；local-helper retry name_scan 放回去重扫（again）。
gateway.candidates 读这里：列出的名字见过一次就算（屏幕描述的除外），在几条记录里见过就是几次。
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from datetime import datetime
from itertools import accumulate

from psycopg import Connection, Cursor
from psycopg.types.json import Jsonb

from .. import authorization
from ..ingest import LEDGER_LOCK
from ..pseudonym import ENTITY_TYPES, Codebook, Dictionary, Pseudonymizer, key, normalize
from ..textview import text_of
from . import Ctx, Projector, errand, screen, voice

CHARS = 1000            # 一次给模型多少字（scripts/name_scan_eval.py 量的：比 2000、4000 列得全，多花两成时间）
LINE = 300              # 一行最长多少字，长的按句子切开
_LETTER = re.compile(r"[^\W\d_]")
_SENTENCE = re.compile(r"(?<=[。！？!?；;])|(?<=\.)(?=\s)")


def _cut(line: str) -> list[str]:
    """长的一行按句子切到 LINE 以内，一句比 LINE 还长的硬切。"""
    if len(line) <= LINE:
        return [line]
    parts, cur = [], ""
    for s in _SENTENCE.split(line):
        if len(s) > LINE:
            *whole, s = (s[i:i + LINE] for i in range(0, len(s), LINE))
            parts += [x for x in (cur, *whole) if x]
            cur = ""
        if len(cur) + len(s) > LINE:
            parts.append(cur)
            cur = ""
        cur += s
    return [*parts, cur]


def lines_of(text: str) -> list[str]:
    """一段字切成要扫的行：空白压成一个空格，长的切开（_cut），不到两个字母、汉字的不要，同一条里重复的只留一行。"""
    out = [p.strip() for raw in normalize(text or "").splitlines() for p in _cut(re.sub(r"\s+", " ", raw).strip())]
    return list(dict.fromkeys(p for p in out if len(_LETTER.findall(p)) >= 2))


def line_hash(line: str) -> int:
    return int.from_bytes(hashlib.sha256(line.encode()).digest()[:8], "big", signed=True)


def text(ctx: Ctx, head: dict) -> str:
    """一条记录（当前版本）要扫的字。口述备忘转出的文字另算（flush 里按 10 分钟取）。"""
    p, kind = head["payload"] or {}, head["kind"]
    if kind == screen.FRAME:
        return "\n".join(x for x in (p.get("window"), p.get("text")) if x)
    if kind == screen.MESSAGE:
        return "\n".join(x for x in (p.get("conversation"), p.get("actor"), p.get("body")) if x)
    return "\n".join(x for x in text_of(head, ctx.get_blob) or () if x)


def wants(rec: dict) -> bool:
    return rec["kind"] in (screen.FRAME, screen.MESSAGE) or not rec["kind"].startswith("screen.")


class NameScanProjector(Projector):
    name = "name_scan"
    version = 1
    tables = ("name_texts", "name_lines")

    def __init__(self) -> None:
        self._buckets = screen.Touched()     # 口述备忘转写好了（voice.py touch）的 10 分钟
        self._errands = errand.Touched()
        self._dropped: set[int] = set()      # 这一批删掉的行的指纹：flush 时没人用的删掉

    def enabled(self, ctx: Ctx) -> bool:
        return ctx.vision is not None

    def fingerprint(self, ctx: Ctx) -> str:
        from ..gateway import SCAN_NAMES_VERSION
        return f"prompt={SCAN_NAMES_VERSION}|chars={CHARS}"

    def wants(self, rec: dict) -> bool:
        return wants(rec)

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        if self._errands.add(rec):
            return
        kinds = [rec["kind"], voice.TRANSCRIPT] if rec["kind"] == voice.MEMO else [rec["kind"]]
        self._drop(cur, "source_id = %s AND kind = ANY(%s) AND ext_id = %s", (rec["source_id"], kinds, rec["ext_id"]))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        if self._errands.add(head):
            return
        self._put(cur, head["source_id"], head["kind"], head["ext_id"], [head["seq"]], head["t_event"], text(ctx, head))
        if head["kind"] == voice.MEMO:
            self._buckets.add(head)

    def touch(self, source_id: str, bucket: datetime) -> None:
        self._buckets.add_bucket(source_id, bucket)

    def flush(self, cur: Cursor, ctx: Ctx | None = None) -> None:
        for source_id, start in self._buckets.take():
            self._drop(cur, "source_id = %s AND kind = %s AND t_event >= %s AND t_event < %s",
                       (source_id, voice.TRANSCRIPT, start, start + screen.BUCKET))
            for head, _, body in voice.docs(cur, source_id, start):
                self._put(cur, source_id, voice.TRANSCRIPT, head["ext_id"], [head["seq"]], head["t_event"], body)
        if ids := self._errands.take():
            self._drop(cur, "kind = %s AND ext_id = ANY(%s)", (errand.DOC, ids))
            seqs = {r["id"]: r["seqs"] for r in cur.execute(
                "SELECT split_part(ext_id, '/', 1) AS id, array_agg(seq ORDER BY seq) AS seqs FROM records WHERE source_id = %s"
                " AND split_part(ext_id, '/', 1) = ANY(%s) AND erased_by IS NULL GROUP BY 1", (errand.SOURCE, ids))}
            for head, title, body in errand.indexed(cur, self.name, ids):
                self._put(cur, head["source_id"], errand.DOC, head["ext_id"], seqs[head["ext_id"]], head["t_event"], f"{title}\n{body}")
        if self._dropped:
            _orphans(cur, list(self._dropped))
            self._dropped = set()

    def discard(self) -> None:
        self._buckets.clear()
        self._errands.take()
        self._dropped = set()

    def progress(self, conn: Connection) -> dict:
        return conn.execute(
            "SELECT (SELECT count(*) FROM name_texts) AS texts, count(*) AS lines, count(scanned_at) AS scanned,"
            " count(error) AS failed, count(*) FILTER (WHERE jsonb_array_length(names) > 0) AS named,"
            " coalesce(sum(length(line)) FILTER (WHERE scanned_at IS NULL), 0) AS waiting_chars FROM name_lines").fetchone()

    def waits(self, ctx: Ctx) -> str | None:
        return None if ctx.sends_out else "先不扫：没有东西会发出这台 Mac（LOCAL_HELPER_CLOUD_KEY、LOCAL_HELPER_AGY 都没配）。配了一样就从最新的扫起"

    def _drop(self, cur: Cursor, where: str, args: tuple) -> None:
        for r in cur.execute(f"DELETE FROM name_texts WHERE {where} RETURNING lines", args):    # where 来自代码里的常量
            self._dropped.update(r["lines"])

    def _put(self, cur: Cursor, source_id: str, kind: str, ext_id: str, seqs: list[int], t_event: datetime, body: str) -> None:
        """换掉这一条以前的那几行：新的一版可能在别的 10 分钟里，以前的不先删掉，没人用的字就留在 name_lines 里，彻底删除也够不着。"""
        self._drop(cur, "source_id = %s AND kind = %s AND ext_id = %s", (source_id, kind, ext_id))
        lines = lines_of(body)
        if not lines:
            return
        hashes = [line_hash(x) for x in lines]
        cur.execute("INSERT INTO name_lines (hash, line, first_seq, pos) SELECT * FROM unnest(%s::bigint[], %s::text[], %s::bigint[],"
                    " %s::int[]) ON CONFLICT DO NOTHING", (hashes, lines, [max(seqs)] * len(lines), list(range(len(lines)))))
        cur.execute("INSERT INTO name_texts (source_id, kind, ext_id, seqs, t_event, lines) VALUES (%s, %s, %s, %s, %s, %s)",
                    (source_id, kind, ext_id, seqs, t_event, hashes))


def _orphans(cur: Cursor, hashes: list[int]) -> None:
    """这几行哪条记录里都没有了：连同列出的名字一起删。名字可以跨行（attribute）：和它们一次扫的别的行上，不全在自己那一行里的名字也去掉。"""
    scans = {r["scanned_at"] for r in cur.execute(
        "DELETE FROM name_lines l WHERE l.hash = ANY(%s) AND NOT EXISTS (SELECT 1 FROM name_texts t WHERE t.lines @> ARRAY[l.hash])"
        " RETURNING scanned_at", (hashes,)) if r["scanned_at"]}
    for r in cur.execute("SELECT hash, line, names FROM name_lines WHERE scanned_at = ANY(%s) AND jsonb_array_length(names) > 0",
                         (list(scans),)).fetchall():
        own = [n for n in r["names"] if key(n["text"]) in key(r["line"])]
        if own != r["names"]:
            cur.execute("UPDATE name_lines SET names = %s WHERE hash = %s", (Jsonb(own), r["hash"]))


def forget(cur: Cursor, seqs: list[int]) -> None:
    """彻底删除（erase.py）当场删：字来自这些记录的那几行（name_texts），别的记录里都没有的行和它们列出的名字。投影器之后照常重算，结果一样。"""
    dropped = {h for r in cur.execute("DELETE FROM name_texts WHERE seqs && %s::bigint[] RETURNING lines", (seqs,)) for h in r["lines"]}
    if dropped:
        _orphans(cur, list(dropped))


# ───────────── 后台活：一次扫一段 ─────────────

def todo(conn: Connection, sources: list[str]) -> list[dict]:
    """下一段要扫的行（最新见到的在前，同一条记录里的按原来的次序），凑够 CHARS 个字；没有要扫的是空列表。只要这些来源里见过的。"""
    out, n = [], 0
    for r in conn.execute("SELECT hash, line FROM name_lines l WHERE scanned_at IS NULL AND EXISTS (SELECT 1 FROM name_texts t"
                          " WHERE t.lines @> ARRAY[l.hash] AND t.source_id = ANY(%s)) ORDER BY first_seq DESC, pos LIMIT 400", (sources,)):
        if out and n + len(r["line"]) > CHARS:
            break
        out.append(r)
        n += len(r["line"]) + 1
    return out


def require(conn: Connection, lines: list[dict], url: str | None) -> None:
    """发以前再看一遍：每一行还在一个获准给这个模型的来源里见过；不是：抛 NotAuthorized。"""
    rows = conn.execute("SELECT x.hash, coalesce(array_agg(DISTINCT t.source_id) FILTER (WHERE t.source_id IS NOT NULL), '{}') AS sources"
                        " FROM unnest(%s::bigint[]) x(hash) LEFT JOIN name_texts t ON t.lines @> ARRAY[x.hash] GROUP BY x.hash",
                        ([x["hash"] for x in lines],)).fetchall()
    may = set(authorization.analyzable(conn, url))
    if any(not may & set(r["sources"]) for r in rows):
        rules = authorization.load(conn)
        at = rules.destination(url)
        raise authorization.NotAuthorized(x for s in sorted({s for r in rows for s in r["sources"]}) if (x := rules.analyzing(s, at)))


def again(conn: Connection) -> int:
    """没扫成的行放回去，后台活接着扫（local-helper retry name_scan）。返回几行。"""
    return conn.execute("UPDATE name_lines SET scanned_at = NULL, error = NULL WHERE error IS NOT NULL").rowcount


def context(lines: list[dict]) -> dict[str, str]:
    return {"text": "\n".join(x["line"] for x in lines), "types": "、".join(ENTITY_TYPES)}


def found(lines: list[dict], ans: dict) -> list[list[dict]]:
    """本地模型的回答（gateway.check_scan 只留真在这几行里的）加上程序按尾巴认出的单位名，记在各自所在的那几行上。"""
    from ..gateway import check_scan
    body = "\n".join(x["line"] for x in lines)
    listed, _ = check_scan(ans, body)
    p = Pseudonymizer(Codebook(), Dictionary(), 0)
    p.apply(body)
    return attribute([x["line"] for x in lines], [*listed, *({"text": v, "type": cat} for cat, v in p.guessed)])


def attribute(lines: list[str], names: list[dict]) -> list[list[dict]]:
    """每个名字记在它所在的行上（大小写、繁简、空格、换行都不算，跨行的记在跨过的每一行上）。"""
    keys = [key(x) for x in lines]
    starts = list(accumulate(map(len, keys), initial=0))
    flat = "".join(keys)
    out: list[list[dict]] = [[] for _ in lines]
    for n in names:
        k, n = key(n["text"]), {"text": n["text"], "type": n["type"]}
        at = flat.find(k) if k else -1
        while at >= 0:
            for i in range(bisect_right(starts, at) - 1, bisect_left(starts, at + len(k))):
                if n not in out[i]:
                    out[i].append(n)
            at = flat.find(k, at + 1)
    return out


def store(conn: Connection, lines: list[dict], names: list[list[dict]] | None, model: str, error: str | None = None) -> None:
    """扫的结果写进这几行：names 和 lines 一一对应；没扫成是 None，带 error（只有类型）。这期间有一行没有了（删了、换了版本）：
    都不写，下次再扫：留下的行上记的名字可能跨着那一行。先拿收件的锁再看，看完、写以前不会有删除夹进来（erase.py）。"""
    from ..gateway import SCAN_NAMES_VERSION
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        if conn.execute("SELECT count(*) AS n FROM name_lines WHERE hash = ANY(%s)", ([x["hash"] for x in lines],)).fetchone()["n"] < len(lines):
            return
        conn.execute("UPDATE name_lines l SET names = x.names, error = %s, model = %s, prompt = %s, scanned_at = now()"
                     " FROM unnest(%s::bigint[], %s::jsonb[]) x(hash, names) WHERE l.hash = x.hash AND l.scanned_at IS NULL",
                     (error, model, SCAN_NAMES_VERSION, [x["hash"] for x in lines],
                      [None] * len(lines) if names is None else [Jsonb(n) for n in names]))
