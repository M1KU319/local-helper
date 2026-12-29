"""读取：检索、时间序列、时间线、状态。给秘书（智能体）和你自己用。

别人传来的参数：写错了的在碰数据库以前抛 ValueError（接口回 422），有没有数据都一样；文字里数据库存不下的
（NUL、落单的代理项）照存的时候那样去掉（client.storable），两边才对得上。"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import TYPE_CHECKING, Callable

import psycopg
from psycopg import Connection

from . import authorization, cjk
from .client import storable
from .db import vector_literal
from .projections import errand
from .projections.describe import DESCRIPTION
from .projections.screen import BUCKET, FRAME, SEGMENT
from .projections.summary import DAY, HOUR, label
from .projections.voice import MEMO, TRANSCRIPT, transcript

if TYPE_CHECKING:
    from .embedder import Embedder

RRF_K = 60
LOOK = 2000                   # search 的 only：最多看几行
SEGMENT_KINDS = (SEGMENT, DESCRIPTION)     # 检索结果里带片段的起止、App、帧、描述
SUMMARY_KINDS = (HOUR, DAY)                # 检索结果里带那一小时、那一天的总结
SCREEN_KINDS = SEGMENT_KINDS + SUMMARY_KINDS   # 都算屏幕帧（screen.frame）这个来源的

# 片段的看图描述（写好了、和片段的帧对得上的），没有是 NULL
_DESCRIPTION_JSON = (
    "CASE WHEN d.what IS NOT NULL THEN jsonb_build_object('what', d.what, 'details', d.details,"
    " 'entities', d.entities, 'category', d.category) END")
_DESCRIPTION_JOIN = (
    " LEFT JOIN screen_descriptions d ON d.source_id = s.source_id AND d.ext_id = s.ext_id"
    " AND d.frame_seqs = s.frame_seqs")
_BUCKET_RE = re.compile(r"([0-9]{1,4})([smhd])")
_BUCKET_UNIT = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
_AGGS = {"avg", "sum", "min", "max", "count"}


def parse_time(v: str | None) -> datetime | None:
    """接受毫秒时间戳（11 到 13 位数字）、秒时间戳（10 位），或 ISO 格式的日期/时间（没写时区按 UTC）。别的写法、空的（不当成没给）抛 ValueError。"""
    if v is None:
        return None
    if re.fullmatch(r"-?\d{10,13}", v):
        return datetime.fromtimestamp(int(v) / (1 if len(v.lstrip("-")) == 10 else 1000), tz=timezone.utc)
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _but(but, start: str, end: str) -> tuple[str, list]:
    """整个落在 but 的哪一段（起、止，None 是不限）里的不要。"""
    sql, args = "", []
    for a, b in but:
        inside = [(f"{start} >= %s", a), (f"{end} < %s", b)]
        sql += " AND NOT (" + (" AND ".join(x for x, v in inside if v is not None) or "TRUE") + ")"
        args += [v for _, v in inside if v is not None]
    return sql, args


def _filters(alias: str, kinds, source, t_from, t_to, but=(), not_kinds=(), not_seqs=(),
             docs: list[tuple[str, str, str]] | None = None) -> tuple[str, list]:
    """docs：只要这几篇（来源，种类，ext_id）；None 是不限。"""
    sql, args = _but(but, f"{alias}.t_event", f"{alias}.t_event")
    if not_kinds:
        sql += f" AND {alias}.kind <> ALL(%s)"
        args.append(list(not_kinds))
    if not_seqs:
        sql += f" AND {alias}.record_seq <> ALL(%s)"
        args.append(list(not_seqs))
    if docs is not None:
        sql += f" AND ({alias}.source_id, {alias}.kind, {alias}.ext_id) IN (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))"
        args += [[d[i] for d in docs] for i in range(3)]
    if kinds:
        sql += f" AND {alias}.kind = ANY(%s)"
        args.append(storable(list(kinds)))
    if source:
        sql += f" AND {alias}.source_id = %s"
        args.append(storable(source))
    if t_from:
        sql += f" AND {alias}.t_event >= %s"
        args.append(t_from)
    if t_to:
        sql += f" AND {alias}.t_event < %s"
        args.append(t_to)
    return sql, args


def load_synonyms(conn: Connection) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in conn.execute("SELECT term, alt FROM synonyms ORDER BY term, alt"):
        out.setdefault(cjk.normalize(r["term"]), []).append(r["alt"])
    return out


# 可以切开的地方：标点、换行、空格。两边都是英文、数字的空格（「Burton Road」「7911 223344」）次一等，附近没有别的才切
_BREAK = re.compile(r"[\n，。、；：！？…｜|（）「」『』“”《》【】!?()\[\]{}<>\"]|[,;.:](?![A-Za-z0-9\\/])|(?<![A-Za-z0-9.,])\s|\s(?![A-Za-z0-9+])")
_SPACE = re.compile(r"\s")


def _edge(body: str, at: int, step: int) -> int:
    """从 at 往外（往左 step 是 -1，往右是 1）延到最近的能切开的地方，最多 20 字；没有就还切在 at。切断的名字、号码换代号时认不出来。"""
    near = range(at, at + 21 * step, step)
    return next((i for rx in (_BREAK, _SPACE) for i in near if not 0 < i < len(body) or rx.match(body, i - 1) or rx.match(body, i)), at)


# 规范化以后几个字还是几个字的一截，和别的字（连着后面叠在它上面的符号）一个一个来
_CHARS = re.compile(r"([\x00-\x7f一-鿿，。、；：？！“”‘’]+(?![\u0300-\u036f\u3099\u309a\uff9e\uff9f]))|.[\u0300-\u036f\u1160-\u11ff\u20d0-\u20ff\u3099\u309a\ufe00-\ufe0f\uff9e\uff9f]*", re.S)


def _lowered(body: str) -> tuple[str, list[int]]:
    """（规范化、小写以后的 body，它的每个字是 body 的第几个字来的）。「…」「½」「™」各变成几个字：前面有几十个，后面的位置就差出去几十个字。"""
    out, at = [], []
    for m in _CHARS.finditer(body):
        out.append(cjk.normalize(m[0]))
        at += range(m.start(), m.end()) if m[1] else [m.start()] * len(out[-1])
    return "".join(out), at


def best_part(body: str, terms: dict[str, float], chars: int) -> tuple[float, str]:
    """body 里最对得上的一段，大约 chars 个字：（有多对得上，那一段）。terms：词 → 多要紧；一段里出现的不同的词加起来越要紧越好，一样的取靠前的；
    一个词都没有的（0）从头取。"""
    (low, where), marks = _lowered(body), []
    for t, w in terms.items():
        t = cjk.normalize(t)
        rx = ("(?<![a-z0-9])" if re.match("[a-z0-9]", t) else "") + re.escape(t) + ("(?![a-z0-9])" if re.fullmatch("[a-z0-9]{1,3}", t) else "")
        if re.fullmatch(rf"(?<![a-z0-9])(?=[a-z]*+\d)[a-z0-9]{{{cjk.SHORTEST},{cjk.LONGEST}}}", t):          # 号码：正文里分几组写的也是它
            rx = r"(?<!\d)" + "[ -]?".join(t)
        marks += [(where[m.start()], where[m.end() - 1] + 1, t, w) for m in re.finditer(rx, low)] if t else []
    marks.sort()
    best, at, first = 0.0, 0, 0
    for i, _, _, _ in marks:
        while marks[first][0] < i - chars // 4:
            first += 1
        inside = {}
        for a, b, t, w in marks[first:]:
            if a >= i - chars // 4 + chars:
                break
            if b <= i - chars // 4 + chars:
                inside[t] = w
        if (score := sum(inside.values())) > best + 1e-9:
            best, at = score, i
    start = max(0, at - chars // 4)
    start, end = _edge(body, start, -1), _edge(body, start + chars, 1)
    s = " ".join(body[start:end].split())
    return best, ("…" if start > 0 else "") + s + ("…" if end < len(body) else "")


def _snippet(body: str, terms: list[str], width: int = 90) -> str:
    """body 里不同的关键词最多的一段，大约 width * 2 个字。"""
    return best_part(body, dict.fromkeys(terms, 1.0), width * 2)[1]


def forms(words: str) -> str:
    """英文词的单数、复数、过去、进行都搜（「bin collection」也搜得到「Bin collections」，「fail」也搜得到「failed」）：全文索引里各是各的词。"""
    def each(w: str) -> str:
        one = re.sub("ies$", "y", w) if w.endswith("ies") else w.removesuffix("s")
        stem = one.removesuffix("e")
        return "|".join(dict.fromkeys((w, one, re.sub("(?<![aeiou])y$", "ie", one) + "s", stem + "ed", stem + "ing")))
    return " ".join(each(w) if re.fullmatch("[A-Za-z]{3,}", w) and not w.isupper() else w for w in words.split())


def rarity(conn: Connection, terms: dict[str, float]) -> dict[str, float]:
    """词 → 多要紧，再乘上它有多少见（0 到 1）：哪一篇都有的词不要紧，只有几篇有的最要紧。"""
    total = conn.execute("SELECT count(*) AS n FROM search_docs").fetchone()["n"]
    out = {}
    for t, w in terms.items():
        if q := cjk.build_tsquery(forms(t)):
            n = conn.execute("SELECT count(*) AS n FROM search_docs WHERE tokens @@ %s::tsquery", (q,)).fetchone()["n"]
            out[t] = w * math.log((total + 1) / (n + 1)) / math.log(total + 2)
    return out


def search(conn: Connection, embedder: Embedder | None, q: str, *, kinds=None, source=None,
           t_from=None, t_to=None, limit: int = 20, mode: str = "auto", expand: bool = True, width: int | None = 90,
           only: Callable[[dict], str | None] | None = None, weights: dict[str, float] | None = None, but=(),
           not_kinds=(), not_seqs=(), docs: list[tuple[str, str, str]] | None = None,
           vector_input: tuple[str, list[float]] | None = None) -> dict:
    """先按种类、来源、时间硬筛，再关键词和向量各找各的，最后把两份排名合成一份。

    屏幕上的字按片段找（kind = screen.segment），片段的看图描述另成一条（kind = screen.description）：
    t_event 是开始时间，另给 t_end、app、window、url、这段里每一帧的编号 frames
    （拿去 /v1/records/{seq} 取那一帧，/v1/frames/{seq}/image 取它的图）和这段的描述 description（还没写是 null）。
    全天的日程（kind = calendar.event）另给 start_day、end_day：是哪天到哪天（都含），t_event 只是手机当时那个时区的零点。
    每小时、每天的总结各成一条（kind = screen.hour、screen.day）：t_event 到 t_end 是那一小时、那一天，
    另给 summary（和 /v1/summaries 的一项一样）。
    口述备忘转出的文字另成一条（kind = voice.transcript）：seq、ext_id、t_event 是那条备忘的，全文用 get_record 取。
    snippet 是关键词前后的一段，大约 width * 2 个字；width 是 None：搜到的那一截全文（最多 4000 字），按意思搜到的另给最像的那一块 chunk（约 800 字）、离得多远 dist。
    only：关键词搜到的一行（t_event、title、body）要不要，要就返回 snippet 围着哪几个字取；给了它就从最近的往前看，最多看 LOOK 行。
    more：对上的不止返回的这些（按意思搜的没有“对上”，不算）。
    but：这几段时间（起、止，None 是不限）里的不要。not_kinds、not_seqs：这几种、这几条记录不要；docs：只在这几篇里找（_filters）。
    不要的都在取前几条以前去掉：先取再去，去掉的多了，该有的就被挤没了。
    weights（词 → 多要紧，见 rarity）：关键词这一路不看 q，沾上一个词就算，按一篇里对上的词加起来多要紧排。
    """
    q = storable(q)
    drop = {"but": but, "not_kinds": not_kinds, "not_seqs": not_seqs, "docs": docs}
    rows, more = [], False
    synonyms = load_synonyms(conn) if expand else {}
    terms = cjk.query_terms(q, synonyms)
    tsq = cjk.build_tsquery(q, synonyms)
    hits: dict[tuple, dict] = {}

    def add(key, row, rank, via, body):
        h = hits.setdefault(key, {
            "seq": row["record_seq"], "source": row["source_id"], "kind": row["kind"],
            "ext_id": row["ext_id"], "t_event": row["t_event"], "title": row.get("title"),
            "snippet": body, "score": 0.0, "matched": [],
        })
        h["score"] += 1.0 / (RRF_K + rank)
        if via not in h["matched"]:
            h["matched"].append(via)

    if weights is not None:
        f_sql, f_args = _filters("d", kinds, source, t_from, t_to, **drop)
        words = [(cjk.build_tsquery(forms(t)), w) for t, w in weights.items()]
        rows, more = _top(lambda n: conn.execute(
            "SELECT * FROM (SELECT d.source_id, d.kind, d.ext_id, d.record_seq, d.t_event, d.title, d.body,"
            " (SELECT sum(w) FROM unnest(%s::text[], %s::float8[]) x(q, w) WHERE d.tokens @@ x.q::tsquery) AS score, ts_rank_cd(d.tokens, a.q) AS often"
            " FROM search_docs d, (SELECT %s::tsquery AS q) a WHERE d.tokens @@ a.q" + f_sql + ") s ORDER BY score DESC, often DESC, t_event DESC LIMIT %s",
            [[q for q, _ in words], [w for _, w in words], " | ".join(q for q, _ in words), *f_args, n]).fetchall(), limit) if words else ([], False)
        for rank, r in enumerate(rows, 1):
            if (r["source_id"], r["kind"], r["ext_id"]) not in hits:
                add((r["source_id"], r["kind"], r["ext_id"]), r, rank, "keyword", r["body"])
    elif tsq and mode in ("auto", "keyword"):
        f_sql, f_args = _filters("d", kinds, source, t_from, t_to, **drop)
        def fetch(n: int) -> list[dict]:
            return conn.execute(
                "SELECT d.source_id, d.kind, d.ext_id, d.record_seq, d.t_event, d.title, d.body,"
                " ts_rank_cd(d.tokens, x.q) AS score"
                " FROM search_docs d, (SELECT %s::tsquery AS q) x"
                " WHERE d.tokens @@ x.q" + f_sql +
                f" ORDER BY {'' if only else 'score DESC, '}d.t_event DESC, d.record_seq DESC, d.seg LIMIT %s", [tsq, *f_args, n]).fetchall()

        if only:
            rows = fetch(LOOK)
            more = len(rows) == LOOK
        else:
            rows, more = _top(fetch, limit)
        rank = 0
        for r in rows:
            key = (r["source_id"], r["kind"], r["ext_id"])
            if key in hits or only and not (about := only(r)):
                continue
            rank += 1
            add(key, r, rank, "keyword", r["body"])
            if only:
                hits[key]["about"] = about
    matched = len(hits)

    if embedder is None and vector_input is None:
        vector = {"status": "off", "detail": "没配向量模型，只按关键词找"}
    elif mode == "keyword" or (not q.strip() and vector_input is None):
        vector = {"status": "off", "detail": "这次只按关键词找"}
    else:
        f_sql, f_args = _filters("c", kinds, source, t_from, t_to, **drop)
        near, vector = _vector_rows(conn, embedder, q, f_sql, f_args, limit, vector_input)
        seen, rank = set(), 0
        for r in near:
            key = (r["source_id"], r["kind"], r["ext_id"])
            if key in seen:
                continue
            seen.add(key)
            rank += 1
            add(key, r, rank, "vector", r["text"])
            if width is None:
                hits[key].update(chunk=r["text"], dist=r["dist"])

    results = sorted(hits.values(), key=lambda h: (-h["score"], -h["t_event"].timestamp()))[:limit]
    for h in results:
        h["score"] = round(h["score"], 6)
        if width:
            h["snippet"] = _snippet(h["snippet"], [h["about"]] if "about" in h else terms, width)
    _dress(conn, results)
    return {
        "query": q,
        "expanded_terms": terms,
        "results": results,
        "vector": vector,
        "more": more or matched > sum("keyword" in h["matched"] for h in results),
        "freshness": freshness_for(conn, found={h["source"] for h in results}, source=source, kinds=kinds),
    }


def by_id(conn: Connection, docs: list[tuple[str, str, str]]) -> list[list[dict]]:
    """不搜，照 docs（来源，种类，ext_id）的次序取检索里的这几篇，一篇一组（长的分几截存），写法和 search 的 results 一样，snippet 是那一截全文。没有的跳过。"""
    out: dict[tuple, list[dict]] = {d: [] for d in docs}
    for r in conn.execute("SELECT source_id, kind, ext_id, record_seq, t_event, title, body FROM search_docs"
                          " WHERE (source_id, kind, ext_id) IN (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[])) ORDER BY seg",
                          [[d[i] for d in docs] for i in range(3)]):
        out[r["source_id"], r["kind"], r["ext_id"]].append({
            "seq": r["record_seq"], "source": r["source_id"], "kind": r["kind"], "ext_id": r["ext_id"], "t_event": r["t_event"], "title": r["title"],
            "snippet": r["body"], "score": 0.0, "matched": []})
    _dress(conn, [h for g in out.values() for h in g])
    return [g for g in out.values() if g]


def _dress(conn: Connection, results: list[dict]) -> None:
    """搜到的几条里：屏幕片段、全天的日程、总结各补上它们另带的那几样（search 的说明）。"""
    segs = [h for h in results if h["kind"] in SEGMENT_KINDS]
    if segs:
        info = {(r.pop("source_id"), r.pop("ext_id")): r for r in conn.execute(
            "SELECT s.source_id, s.ext_id, s.t_end, s.app, s.window_name AS window, s.url, s.frame_seqs AS frames,"
            f" {_DESCRIPTION_JSON} AS description FROM screen_segments s{_DESCRIPTION_JOIN}"
            " WHERE (s.source_id, s.ext_id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
            ([h["source"] for h in segs], [h["ext_id"] for h in segs]))}
        for h in segs:
            h.update(info.get((h["source"], h["ext_id"]), {}))   # 片段表正在重算这 10 分钟时，这一条先不带
    if dated := [h["seq"] for h in results if h["kind"] == "calendar.event"]:      # 全天的日程是哪几天，照手机写的日期（ALL_DAY）
        days = {r.pop("record_seq"): r for r in conn.execute(
            f"SELECT record_seq, data->>'start_day' AS start_day, data->>'end_day' AS end_day FROM events WHERE record_seq = ANY(%s) AND {ALL_DAY}", (dated,))}
        for h in results:
            h.update(days.get(h["seq"], {}))
    sums = [h for h in results if h["kind"] in SUMMARY_KINDS]
    if sums:
        info = {(r["source"], r["level"], r["t_start"]): r for r in conn.execute(
            _SUMMARIES + " WHERE (source_id, level, t_start) IN"
            " (SELECT * FROM unnest(%s::text[], %s::text[], %s::timestamptz[]))",
            ([h["source"] for h in sums], ["hour" if h["kind"] == HOUR else "day" for h in sums],
             [h["ext_id"] for h in sums]))}
        for h in sums:
            r = info.get((h["source"], "hour" if h["kind"] == HOUR else "day", h["t_event"]))
            if r:   # 正好在重写这一条时，先不带
                h.update(t_end=r["t_end"], summary=_summary(r))


def unread(conn: Connection, *names: str) -> dict:
    """投影器 names 里走得最慢的那个还没看过的日志有几条（behind，最多数到 10000；重建期间会比较大），投不出来的有几条（failed）。这些都查不到。"""
    return conn.execute("SELECT (SELECT count(*) FROM (SELECT 1 FROM records WHERE seq > (SELECT min(COALESCE(p.cursor_seq, 0)) FROM unnest(%s::text[]) n"
                        " LEFT JOIN projections p ON p.name = n) LIMIT 10000) x) AS behind,"
                        " (SELECT count(DISTINCT record_seq) FROM projection_errors WHERE name = ANY(%s)) AS failed", (list(names), list(names))).fetchone()


def unknown(conn: Connection, *, kinds=None, source: str | None = None, made=()) -> str | None:
    """筛的种类、来源里从来没收到过的：说是哪一个、有哪些可用；都收到过的是 None。写错一个字母查出来是空的，看着就像没有这回事。
    made：不是收进来的、投影器另外写出来的几种，也算有。"""
    for k in storable(list(kinds or ())):
        if k not in made and not conn.execute("SELECT 1 FROM records WHERE kind = %s LIMIT 1", (k,)).fetchone():
            has = {r["kind"] for r in conn.execute("SELECT DISTINCT kind FROM records")}
            return f"没有 {k} 这一种（kind），有的是：{'、'.join(sorted(has.union(made))) or '还什么都没有'}"
    has = {r["source_id"] for r in conn.execute("SELECT source_id FROM sources")} if source else set()
    return f"没有 {source} 这个来源（source），有的是：{'、'.join(sorted(has)) or '还什么都没有'}" if source and storable(source) not in has else None


def _chunks_dim(conn: Connection) -> int | None:
    """chunks 表里向量列现在是几维（向量投影器按当前模型设的）。还没设过返回 None。"""
    r = conn.execute("SELECT atttypmod AS d FROM pg_attribute"
                     " WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'").fetchone()
    return r["d"] if r and r["d"] > 0 else None


def _top(fetch: Callable[[int], list[dict]], limit: int) -> tuple[list[dict], bool]:
    """fetch(n) 取最前面 n 行，取到够 limit 篇为止：（取到的，后面还有没有）。一篇长的分很多截存，最前面的可能全是它的，
    别的就被挤没了，这时多取几倍。"""
    n = max(limit * 5, 50)
    while len(rows := fetch(n)) == n and len({(r["source_id"], r["kind"], r["ext_id"]) for r in rows}) < limit:
        n *= 4
    return rows, len(rows) == n


def _vector_rows(conn: Connection, embedder: Embedder | None, q: str, f_sql: str, f_args: list,
                 limit: int, vector_input=None) -> tuple[list, dict]:
    """按意思找，最像的 limit 篇以上。模型连不上、向量库还是按别的模型建的：都不报错，只是这部分跳过，并说明原因。"""
    if vector_input is None:
        from .embedder import EmbedderError

        # 看得到的来源没有一个获准给这个向量模型：里面没有可找的，要找的话也不送过去
        rules = authorization.load(conn)
        at = rules.destination(embedder.url)
        sources = [r["source_id"] for r in conn.execute("SELECT source_id FROM sources")]
        if all(rules.analyzing(s, at) for s in sources):
            return [], {"status": "not_authorized", "detail": f"没有来源获准在 {at} 上算向量，这次只按关键词找"} if sources else {
                "status": "ok", **unread(conn, "vectors")}
        try:
            qvec = embedder.embed_query(q)
            space = embedder.space
        except EmbedderError as e:
            return [], {"status": "unavailable", "detail": f"向量模型暂时用不了，这次只按关键词找：{e}"}
    else:
        space, qvec = vector_input

    p = conn.execute("SELECT fingerprint, cursor_seq FROM projections WHERE name = 'vectors'").fetchone()
    built_for = (p["fingerprint"] if p else "").split("|")[0]
    if built_for != space or _chunks_dim(conn) != len(qvec):
        return [], {"status": "not_ready",
                    "detail": f"向量库是按 {built_for or '（还没建）'} 建的，现在的模型是 {space}；"
                              "向量投影器下次运行时会自动重建，这次只按关键词找"}
    qv = vector_literal(qvec)
    late = unread(conn, "vectors")                # 找以前先数：数完才收进来的，多算一条不要紧，不会漏说

    def fetch(n: int) -> list[dict]:
        """最像的 n 块。向量索引由近到远地走，边走边筛（时间、种类），走到 hnsw.max_scan_tuples 块还没凑够也会停：没凑够的不用它，
        把筛剩下的一块一块比一遍，就一块不漏。"""
        for index in ("on", "off"):
            conn.execute(f"SET LOCAL enable_indexscan = {index}")
            rows = conn.execute(
                "SELECT c.source_id, c.kind, c.ext_id, c.record_seq, c.t_event, c.text,"
                " c.embedding <=> %s::vector AS dist FROM chunks c WHERE c.space = %s AND c.refused IS NULL" + f_sql +
                " ORDER BY c.embedding <=> %s::vector LIMIT %s", [qv, space, *f_args, qv, n]).fetchall()
            if len(rows) == n:
                break
        conn.execute("SET LOCAL enable_indexscan = on")             # 外面还有一层事务时，设了的会一直留到那一层完
        return rows

    try:
        with conn.transaction():
            conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")         # 筛掉的多，一趟不够就接着往远处走
            rows, _ = _top(fetch, limit)
    except psycopg.Error as e:  # 比如正好在重建、维度刚改
        return [], {"status": "not_ready", "detail": f"向量库正在变动，这次只按关键词找：{e}"}
    return rows, {"status": "ok", "space": space, **late}


def freshness(conn: Connection, sources: list[str]) -> dict:
    """每个来源的数据新到什么时候。回答里的“截至某时”从这里取，不让模型自己编。"""
    if not sources:
        return {}
    out: dict = {s: None for s in sources}   # None：这个来源从来没送过数据
    for r in conn.execute(
            "SELECT source_id, last_received, last_event FROM sources WHERE source_id = ANY(%s)",
            (list(sources),)):
        out[r["source_id"]] = {"last_received": r["last_received"], "last_event": r["last_event"]}
    return out


def freshness_for(conn: Connection, *, found=(), source: str | None = None, kinds=None) -> dict:
    """每个读接口都附带的“截至某时”。

    按来源筛选：给那个来源。按种类筛选：给记录过这些种类的来源（片段 screen.segment、描述 screen.description 算 screen.frame，
    备忘的文字 voice.transcript 算 voice.memo，办的一件事 errand.doc 算 errand.said）。
    都没筛选，或者按种类一个来源也对不上：给全部来源。
    结果里出现过的来源总在里面。这样“没找到”也带着“截至某时”。
    """
    if source:
        wanted = {storable(source)}
    elif kinds:
        wanted = {r["source_id"] for r in conn.execute(
            "SELECT s.source_id FROM sources s WHERE EXISTS ("
            " SELECT 1 FROM records r WHERE r.source_id = s.source_id AND r.kind = ANY(%s))",
            ([FRAME if k in SCREEN_KINDS else MEMO if k == TRANSCRIPT else errand.SAID if k == errand.DOC else k for k in storable(list(kinds))],))}
    else:
        wanted = set()
    wanted |= set(found)
    if not wanted and not source:
        wanted = {r["source_id"] for r in conn.execute("SELECT source_id FROM sources")}
    return freshness(conn, sorted(wanted))


def series_kinds(series: str) -> list[str]:
    """时间序列名是“种类”或“种类.字段”，比如 health.sample.heart_rate。列出它可能来自的种类。"""
    parts = series.split(".")
    return [".".join(parts[:i]) for i in range(len(parts), 0, -1)]


def list_records(conn: Connection, *, kinds=None, source=None, t_from=None, t_to=None,
                 limit: int = 100, newest_first: bool = True, offset: int = 0) -> list[dict]:
    """时间线：每条记录的当前版本（已声明删除的不列）。"""
    f_sql, f_args = _filters("r", kinds, source, t_from, t_to)
    order = "DESC" if newest_first else "ASC"
    return conn.execute(
        "SELECT r.seq, r.source_id AS source, r.kind, r.ext_id, r.t_event, r.t_event_end,"
        " r.tz_offset_min, r.t_captured, r.t_received, r.payload"
        " FROM records r WHERE NOT r.gone" + f_sql +
        " AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind"
        "   AND n.ext_id = r.ext_id AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))"
        f" ORDER BY r.t_event {order}, r.seq {order} LIMIT %s OFFSET %s",
        [*f_args, limit, offset],
    ).fetchall()


def _evenly(conn: Connection, sql: str, args: list, limit: int) -> list[dict]:
    """sql 选出来的行（有 t_start 这一列），按时间均匀地取 limit 行，从早到晚；每行另带一共有几行（total）。
    只取最新的（最早的）limit 行，一长段时间就只剩一头了。"""
    return conn.execute(
        f"SELECT * FROM (SELECT q.*, row_number() OVER (ORDER BY q.t_start) - 1 AS i, count(*) OVER () AS total FROM ({sql}) q) x"
        " WHERE i = 0 OR total <= %s OR i * %s / total > (i - 1) * %s / total ORDER BY i", [*args, limit, limit, limit]).fetchall()


def list_segments(conn: Connection, *, source=None, t_from=None, t_to=None, limit: int = 100,
                  newest_first: bool = True, but=(), evenly: bool = False, docs: list[tuple[str, str, str]] | None = None) -> list[dict]:
    """屏幕片段（时间线用）：和 [t_from, t_to) 有重叠的段，不带字，带看图描述（还没写是 null）。but、docs 同 search，evenly 见 _evenly。"""
    sql, args = _but(but, "s.t_start", "s.t_end")
    if source:
        sql += " AND s.source_id = %s"
        args.append(storable(source))
    if t_from:
        sql += " AND s.t_end >= %s AND s.t_start >= %s::timestamptz - %s"   # 一段不超过 10 分钟，后一个条件让它走时间索引
        args += [t_from, t_from, BUCKET]
    if t_to:
        sql += " AND s.t_start < %s"
        args.append(t_to)
    if docs is not None:
        mine = [d for d in docs if d[1] == SEGMENT]
        sql += " AND (s.source_id, s.ext_id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))"
        args += [[d[0] for d in mine], [d[2] for d in mine]]
    order = "DESC" if newest_first else "ASC"
    sql = (
        "SELECT s.source_id AS source, s.ext_id, s.display, s.t_start, s.t_end, s.app, s.window_name AS window, s.url,"
        f" s.frame_seqs AS frames, {_DESCRIPTION_JSON} AS description FROM screen_segments s{_DESCRIPTION_JOIN}"
        " WHERE TRUE" + sql)
    if evenly:
        return _evenly(conn, sql, args, limit)
    return conn.execute(sql + f" ORDER BY s.t_start {order}, s.ext_id {order} LIMIT %s", [*args, limit]).fetchall()


_SUMMARIES = (
    "SELECT source_id AS source, level, day, t_start, t_end, tz_offset_min, summary, blocks, entities, done, open,"
    " timeline, apps, error, model, prompt FROM screen_summaries")


def _summary(r: dict) -> dict:
    """表里一行总结 → 接口里的一项。blocks、timeline 里的时间是本地的 HH:MM。"""
    out = {"source": r["source"], "level": r["level"], "label": label(r), "day": r["day"],
           "t_start": r["t_start"], "t_end": r["t_end"], "tz_offset_min": r["tz_offset_min"], "summary": r["summary"]}
    if r["level"] == "hour":
        out.update(blocks=r["blocks"], entities=r["entities"])
    else:
        out.update(done=r["done"], open=r["open"], timeline=r["timeline"], apps=r["apps"])
    return {**out, "error": r["error"], "model": r["model"], "prompt": r["prompt"]}


def list_summaries(conn: Connection, *, level: str | None = None, source=None, t_from=None, t_to=None,
                   limit: int = 100, newest_first: bool = True, but=(), evenly: bool = False,
                   docs: list[tuple[str, str, str]] | None = None) -> list[dict]:
    """每小时、每天的总结：和 [t_from, t_to) 有重叠的。but、docs 同 search。evenly 见 _evenly，只算写出来了的。"""
    sql, args = _but(but, "t_start", "t_end - interval '1 microsecond'")
    if level:
        sql += " AND level = %s"
        args.append(level)
    if source:
        sql += " AND source_id = %s"
        args.append(storable(source))
    if t_from:
        sql += " AND t_end > %s"
        args.append(t_from)
    if t_to:
        sql += " AND t_start < %s"
        args.append(t_to)
    if docs is not None:
        mine = [d for d in docs if d[1] in SUMMARY_KINDS]
        sql += " AND (source_id, level, t_start) IN (SELECT * FROM unnest(%s::text[], %s::text[], %s::timestamptz[]))"
        args += [[d[0] for d in mine], ["hour" if d[1] == HOUR else "day" for d in mine], [d[2] for d in mine]]
    if evenly:
        return [{**_summary(r), "total": r["total"]} for r in _evenly(conn, _SUMMARIES + " WHERE summary <> ''" + sql, args, limit)]
    order = "DESC" if newest_first else "ASC"
    return [_summary(r) for r in conn.execute(
        _SUMMARIES + " WHERE TRUE" + sql + f" ORDER BY t_start {order}, level = 'hour' {order} LIMIT %s",
        [*args, limit]).fetchall()]


def get_record(conn: Connection, seq: int) -> dict | None:
    rec = conn.execute(
        "SELECT seq, source_id AS source, kind, ext_id, content_sha256, t_event, t_event_end,"
        " tz_offset_min, t_captured, t_received, device_id, batch_sha256, gone, erased_by, image_erased_by, payload"
        " FROM records WHERE seq = %s", (seq,)).fetchone()
    if not rec:
        return None
    rec["blobs"] = conn.execute(
        "SELECT rb.sha256, rb.role, rb.name, COALESCE(rb.mime, b.mime) AS mime, b.byte_size"
        " FROM record_blobs rb JOIN blobs b USING (sha256) WHERE rb.record_seq = %s", (seq,)).fetchall()
    rec["versions"] = conn.execute(
        "SELECT seq, t_captured, t_received, gone, content_sha256, erased_by FROM records"
        " WHERE source_id = %s AND kind = %s AND ext_id = %s ORDER BY t_captured DESC, seq DESC",
        (rec["source"], rec["kind"], rec["ext_id"])).fetchall()
    # 当前版本：没删的（erase.py）版本里采集时间最新的那版
    rec["is_current"] = next((v["seq"] for v in rec["versions"] if v["erased_by"] is None), None) == seq
    if rec["kind"] == FRAME:
        rec["video"] = frame_video(conn, rec["source"], rec["ext_id"])
    if rec["kind"] == MEMO:     # Mac 上转出的文字（voice.py）：还没转、不是带录音的当前版本、删了是 None
        rec["transcript"] = transcript(conn, seq)
    if rec["source"] == errand.SOURCE:      # 办的这件事整篇（errand.py）：每一格填了什么、依据；全删了是 None
        rec["errand"] = next(({"id": h["ext_id"], "title": title, "text": body} for h, title, body in errand.docs(conn, [errand.id_of(rec["ext_id"])])), None)
    rec["freshness"] = freshness(conn, [rec["source"]])
    return rec


def frame_video(conn: Connection, source: str, ext_id: str) -> dict | None:
    """这一帧的图在哪个 MP4 段的第几帧（screen_video 投影）。还没压进 MP4、或者 Screenpipe 扣下了截图：None。"""
    return conn.execute(
        "SELECT video_seq AS seq, video_ext_id AS ext_id, offset_index, sha256 FROM screen_frame_video"
        " WHERE source_id = %s AND frame_ext_id = %s ORDER BY video_seq DESC LIMIT 1", (source, ext_id)).fetchone()


def frame_image(conn: Connection, seq: int) -> dict | None:
    """一帧的图从哪儿取。不是屏幕帧：None。
    {"blob": {sha256, mime, byte_size}}：老帧，记录自己带着图（JPEG，最早的试跑是 WebP）；
    {"video": {...}}：在 MP4 段里；{"erased": 删除记录的编号}：这一帧或它的图删了（erase.py）；{}：还没有图。"""
    rec = conn.execute("SELECT source_id, kind, ext_id, erased_by, image_erased_by FROM records WHERE seq = %s",
                       (seq,)).fetchone()
    if not rec or rec["kind"] != FRAME:
        return None
    if rec["erased_by"] or rec["image_erased_by"]:
        return {"erased": rec["erased_by"] or rec["image_erased_by"]}
    blob = conn.execute("SELECT rb.sha256, b.mime, b.byte_size FROM record_blobs rb JOIN blobs b USING (sha256)"
                        " WHERE rb.record_seq = %s AND rb.role = 'original'", (seq,)).fetchone()
    if blob:
        return {"blob": blob}
    video = frame_video(conn, rec["source_id"], rec["ext_id"])
    return {"video": video} if video else {}


def list_series(conn: Connection) -> list[dict]:
    return conn.execute(
        "SELECT series, count(DISTINCT key) AS keys, count(*) AS points, min(t) AS first, max(t) AS last"
        " FROM ts_points GROUP BY series ORDER BY series").fetchall()


def query_series(conn: Connection, series: str, *, key: str | None = None, t_from=None, t_to=None,
                 bucket: str | None = None, agg: str = "avg", tz_offset_min: int = 0,
                 limit: int = 10000) -> dict:
    """一条时间序列：原始的点，或者按 bucket 汇总。最多 limit 个；还有没给出来的，truncated 是 true。"""
    if agg not in _AGGS:
        raise ValueError(f"agg 只能是 {sorted(_AGGS)}")
    if abs(tz_offset_min) > 24 * 60:
        raise ValueError("tz_offset_min 是当地时间比 UTC 早几分钟，不超过一天（1440）")
    m = _BUCKET_RE.fullmatch(bucket) if bucket else None
    if bucket and not (m and int(m[1])):
        raise ValueError("bucket 的写法：1 到 9999 的数字加单位，如 5m、1h、1d")

    where, args = "series = %s", [storable(series)]
    if key is not None:
        where += " AND key = %s"
        args.append(storable(key))
    if t_from:
        where += " AND t >= %s"
        args.append(t_from)
    if t_to:
        where += " AND t < %s"
        args.append(t_to)

    if not m:
        rows = conn.execute(
            f"SELECT t, key, value, lat, lon, t_end, attrs FROM ts_points WHERE {where}"
            " ORDER BY t LIMIT %s", [*args, limit + 1]).fetchall()          # 多取一个：知道后面还有没有
        return {"series": series, "bucket": None, "points": rows[:limit], "truncated": len(rows) > limit}

    interval = timedelta(**{_BUCKET_UNIT[m.group(2)]: int(m.group(1))})
    # 按当地时间对齐：把起点挪到当地的零点
    origin = datetime(2001, 1, 1, tzinfo=timezone.utc) - timedelta(minutes=tz_offset_min)
    rows = conn.execute(
        f"SELECT date_bin(%s, t, %s) AS t, key, {agg}(value) AS value, count(*) AS n"
        f" FROM ts_points WHERE {where} GROUP BY 1, 2 ORDER BY 1, 2 LIMIT %s",
        [interval, origin, *args, limit + 1]).fetchall()
    return {"series": series, "bucket": bucket, "agg": agg, "points": rows[:limit], "truncated": len(rows) > limit}


# 全天的日程：手机另写着是哪几天（start_day、end_day，都含），在哪个时区都是那几天。起止的毫秒数是手机当时那个时区的零点，换了时区就差一天：不看它。
# 日期认不出的、先后反了的不算（gateway._all_day 是同一个规矩），照起止的时刻
ALL_DAY = ("(" + " AND ".join(rf"data->>'{k}' ~ '^\d{{4}}-\d\d-\d\d$' AND pg_input_is_valid(data->>'{k}', 'date')" for k in ("start_day", "end_day"))
           + " AND data->>'start_day' <= data->>'end_day')")


def list_events(conn: Connection, *, type_: str | None = None, identifier: str | None = None,
                t_from=None, t_to=None, limit: int = 50, but=(), evenly: bool = False, tz: tzinfo | None = None,
                source: str | None = None, offset: int = 0) -> list[dict]:
    """事件表：和 [t_from, t_to) 有重叠的（没写到什么时候为止的，看开始那一刻）。全天的日程按日期比：t_from、t_to 在 tz（没给就是它们自己带的时区）是哪天。
    but 同 search（全天的不去掉：but 是一天里的一段），evenly 见 _evenly。"""
    def day(t: datetime) -> str:
        return (t.astimezone(tz) if tz else t).date().isoformat()

    sql, args = _but(but, "t_start", "COALESCE(t_end, t_start)")
    where = f"({ALL_DAY} IS TRUE OR (TRUE{sql}))"
    if source is not None:
        where += " AND source_id = %s"
        args.append(source)
    if type_:
        where += " AND type = %s"
        args.append(storable(type_))
    if identifier:
        where += " AND identifiers @> ARRAY[%s]"
        args.append(storable(identifier))
    if t_from:
        where += f" AND CASE WHEN {ALL_DAY} THEN data->>'end_day' >= %s ELSE t_start >= %s OR t_end > %s END"
        args += [day(t_from), t_from, t_from]
    if t_to:
        where += f" AND CASE WHEN {ALL_DAY} THEN data->>'start_day' <= %s ELSE t_start < %s END"
        args += [day(t_to - timedelta(microseconds=1)), t_to]
    sql = ("SELECT event_id, type, t_start, t_end, title, identifiers, data, source_id AS source,"
           f" record_seq, extractor, extractor_version FROM events WHERE {where}")
    if evenly:
        return _evenly(conn, sql, args, limit)
    return conn.execute(sql + " ORDER BY t_start DESC NULLS LAST, event_id LIMIT %s OFFSET %s", [*args, limit, offset]).fetchall()


def event_types(conn: Connection) -> list[str]:
    return [r["type"] for r in conn.execute("SELECT DISTINCT type FROM events ORDER BY type")]


def undated_events(conn: Connection, *, type_: str | None = None, identifier: str | None = None, t_from=None, t_to=None) -> int:
    """按时间段查时，对得上种类、编号，可是没写清几点开始、说不准在不在这段里的有几条：list_events 查不到它们。"""
    sql, args = "t_start IS NULL", []
    if type_:
        sql += " AND type = %s"
        args.append(storable(type_))
    if identifier:
        sql += " AND identifiers @> ARRAY[%s]"
        args.append(storable(identifier))
    if t_from:                                  # 知道什么时候结束的：早就结束了的不算；没给 to 的，list_events 认得出
        sql += " AND (t_end IS NULL OR t_end > %s)" if t_to else " AND t_end IS NULL"
        args += [t_from] if t_to else []
    return conn.execute(f"SELECT count(*) AS n FROM events WHERE {sql}", args).fetchone()["n"]


def bookmark(cursor, name: str = "") -> tuple[list[str], dict[str, dict]]:
    """采集器的书签（collectors/drain.py 的 Mark）里说的：还没收成的（没搬成的那几个，和从第几个起停住了），一样一句；
    丢了的，哪个文件夹、哪张表 → {n, last, why, day}。"""
    stuck, lost = [], {}
    for k, v in cursor.items() if isinstance(cursor, dict) else ():
        if k == "stuck" and isinstance(v, dict):
            stuck += [f"{name} {i}：{why}" for i, why in v.items()]
        elif k == "down" and isinstance(v, dict):
            since = f"从第 {v['from']} 个起" if "from" in v else "整个"
            stuck.append(f"{name} {since}停住了（{v.get('day')} 起）：{v.get('why')}")
        elif k == "lost" and isinstance(v, dict):       # 邮件写在文件夹自己那一项里；搬运器放在一起，按哪张表
            lost |= {table: x for table, x in ({name: v} if "n" in v else v).items() if isinstance(x, dict)}
        else:
            more = bookmark(v, k)
            stuck, lost = stuck + more[0], lost | more[1]
    return stuck, lost


def gone(where: str, x: dict) -> str:
    """丢了的一样，写成一句。"""
    return f"{where} 丢了 {x.get('n')} 个，最后一个是第 {x.get('last')} 个（{x.get('day')}）：{x.get('why')}"


def status(conn: Connection, stale_hours: int, projectors: list, ctx) -> dict:
    now = datetime.now(timezone.utc)
    sources = conn.execute(
        "SELECT s.source_id, s.device_id, d.name AS device_name, s.first_received, s.last_received,"
        " s.last_event, s.record_count, s.cursor FROM sources s LEFT JOIN devices d USING (device_id)"
        " ORDER BY s.source_id").fetchall()
    for s in sources:
        age = (now - s["last_received"]).total_seconds() / 3600 if s["last_received"] else None
        s["hours_since_last_received"] = round(age, 2) if age is not None else None
        s["stale"] = age is None or age > stale_hours
        # stuck：那头还有、没收成的；空的就是都收了。lost：没收成，那头又删掉了的，找不回来
        s["stuck"], lost = bookmark(s.pop("cursor"))
        s["lost"] = [gone(where, x) for where, x in lost.items()]

    # 投影器的状态、出错的原因里写着正在做哪一段、哪个来源：有来源不许这台设备看的，这两样不给
    whole = conn.execute("SELECT (SELECT count(*) FROM sources) = (SELECT count(*) FROM public.sources) AS whole").fetchone()["whole"]
    head = conn.execute("SELECT COALESCE(max(seq), 0) AS head FROM records").fetchone()["head"]
    rows = {r["name"]: r for r in conn.execute("SELECT * FROM projections")}
    errors = {r["name"]: r["n"] for r in conn.execute(
        "SELECT name, count(*) AS n FROM projection_errors GROUP BY name")}
    projections = []
    for p in projectors:
        r = rows.get(p.name)
        cursor = r["cursor_seq"] if r else 0
        # 日志编号中间可能有空号（被拒的上传也会用掉编号），所以数一下，而不是拿编号相减
        lag = conn.execute("SELECT count(*) AS n FROM records WHERE seq > %s", (cursor,)).fetchone()["n"]
        projections.append({
            "name": p.name, "version": p.version, "enabled": p.enabled(ctx),
            "cursor_seq": cursor, "lag": lag,
            "updated_at": r["updated_at"] if r else None, "errors": errors.get(p.name, 0),
            "fingerprint": (r["fingerprint"] or None) if r else None,
            "last_error": r["last_error"] if r and whole else None,          # 卡住的原因，比如连不上向量模型
            "last_error_at": r["last_error_at"] if r else None,
            "progress": p.progress(conn) if p.enabled(ctx) else None,   # 后台活的进度，比如描述了多少段
            "waits": p.waits(ctx) if p.enabled(ctx) else None,    # 照现在的配置先不做的，为什么：剩着的不是做完了，也不是卡住了
            "state": r["state"] if r and whole else None,                   # 后台活自己的状态：现在在干什么、等什么
        })
    blobs = conn.execute("SELECT count(*) AS n, COALESCE(sum(byte_size), 0) AS bytes FROM blobs").fetchone()
    return {
        "server_time": now,
        "log_head_seq": head,
        "blobs": {"count": blobs["n"], "bytes": int(blobs["bytes"])},
        "sources": sources,
        "stale_sources": [s["source_id"] for s in sources if s["stale"]],
        "projections": projections,
        "embedder": ctx.embedder.describe() if ctx.embedder is not None else None,
    }
