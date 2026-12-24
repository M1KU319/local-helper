"""检查清单的一条看到哪儿了（docs/秘书后台.md「心跳」）：哪些还没给它看过，从什么时候看起。

新不新不看事情发生在几点：邮件、手机断网时攒着的记录晚到，备忘晚转成文字，看图描述、总结晚写出来。看的是上次看的那一刻它在不在检索里。
每看一次，留底（audit.check）里记两样：
  upto  这一次看得到哪儿为止：总账投到第几条（seq）、后台写出来的字到几点（at）；向量投影器常落后，按意思搜得到哪儿为止另记（meaning）
  left  搜到了、资料里没放下的（和 found 一样的写法），先没放下的在前。一直留到给它看为止：不管过了多久、下一次搜不搜得到
下一次给它看的，两样：
  Fresh.docs  比上次的 upto 新的，去掉以前看这一条时已经给过的（found；后来又变了的除外）。最多到上次看以前 BACK，在里面搜。
  Fresh.kept  上次的 left：照编号直接放进资料，不搜。彻底删了的、有了新版本的（新版本算新的）去掉。
从它们里最早的一件看起，最晚从上次看的时刻看起。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from psycopg import Connection

from ..projections import summary, voice
from ..projections.describe import DESCRIPTION
from ..projections.screen import BUCKET, SEGMENT
from . import AUDIT_CHECK, PROACTIVE, SERVER, SOURCE

BACK = timedelta(days=7)        # 晚到的最多找上次看以前多久发生的
MADE = [SEGMENT, DESCRIPTION, summary.HOUR, summary.DAY, voice.TRANSCRIPT]         # 后台后写出来的：不是一条记录投出来就有
OWN = [PROACTIVE, "chat.conversation"]          # 秘书自己说的话、对话的标题：不是新资料

# 后台写出来的字：是哪一段时间的（t）、几点写的（at）
_WRITTEN = """SELECT source_id, t_event AS t, transcribed_at AS at FROM voice_transcripts UNION ALL
 SELECT source_id, t_start, described_at FROM screen_descriptions UNION ALL SELECT source_id, t_start, summarized_at FROM screen_summaries"""

# 检索里的每一件：发生在什么时候（t 到 till）、留底里写的编号（ref，总结没有）、总账里哪一条带来的（seq）、后台几点写的（at）
_DOCS = """SELECT source_id, kind, ext_id, min(t_event) AS t, max(t_event) AS till, max(record_seq) AS ref, max(record_seq) AS seq, NULL::timestamptz AS at
  FROM search_docs WHERE kind <> ALL(%(made)s) AND t_event >= %(floor)s GROUP BY 1, 2, 3
 UNION ALL SELECT d.source_id, d.kind, d.ext_id, d.t_event, d.t_event, d.record_seq, d.record_seq, v.transcribed_at
  FROM search_docs d JOIN voice_transcripts v ON v.record_seq = d.record_seq WHERE d.kind = %(transcript)s AND d.seg = 0 AND d.t_event >= %(floor)s
 UNION ALL SELECT s.source_id, %(segment)s, s.ext_id, s.t_start, s.t_end, s.frame_seqs[1], (SELECT max(x) FROM unnest(s.frame_seqs) x),
   CASE WHEN d.what IS NOT NULL THEN d.described_at END
  FROM screen_segments s LEFT JOIN screen_descriptions d ON d.source_id = s.source_id AND d.ext_id = s.ext_id AND d.frame_seqs = s.frame_seqs
  WHERE s.t_start >= %(floor)s
 UNION ALL SELECT source_id, CASE level WHEN 'hour' THEN %(hour)s ELSE %(day)s END, NULL, t_start, t_end, NULL, NULL, summarized_at
  FROM screen_summaries WHERE summary IS NOT NULL AND t_start >= %(floor)s"""


@dataclass
class Fresh:
    """这一次给它看的。since：从什么时候看起。last：上次看的时刻（没看过的是一个周期以前），那时还没过完的日程每次都给。
    at：列出有哪些没给它看过的那一刻，比开始心跳晚（先跑了跟进、体检、别的条目），这中间来的也在里面。
    docs：还没给它看过的（来源，种类，ext_id）；kept：上次没放下的，同样的写法。看完由 gateway.gather 填 left（搜到了、没放下的）、failed（按意思搜没做成）。"""
    since: datetime
    last: datetime
    at: datetime
    docs: list[tuple[str, str, str]]
    kept: list[tuple[str, str, str]]
    refs: set[tuple]                 # docs 在留底里的写法（ref）
    upto: dict
    under: int                       # 它们里总账编号最小的那一条的前一条
    before: dict | None              # 上次的 upto
    rest: list[dict]                 # 上次的 left，去掉再也给不了的
    left: list[dict] = field(default_factory=list)
    failed: bool = False

    def record(self, found: list[dict]) -> dict:
        """留底里记的两样（found：这次给它看了的）。按意思搜没做成的，这次只有关键词对得上的给它看过：按意思搜得到哪儿还算上次的
        （没有上次的，算到这次该看的那几篇以前）。"""
        upto = self.upto
        if self.failed and upto["meaning"]:
            upto = {**upto, "meaning": (self.before or {}).get("meaning") or {"seq": self.under, "at": self.since.isoformat()}}
        given = {ref(x["kind"], x["seq"], x["t"]) for x in found}
        left = {ref(x["kind"], x["seq"], x["t"]): x for x in self.rest}
        left |= {k: x for x in self.left if (k := ref(x["kind"], x["seq"], x["t"])) in self.refs and k not in left}
        return {"upto": upto, "left": [x for k, x in left.items() if k not in given]}


def ref(kind: str, seq: int | None, t: str | datetime) -> tuple:
    """留底里的一件是哪一件。总结认时间：从检索来的带编号，照时间列的不带。片段和它的描述是一件。"""
    if kind in (summary.HOUR, summary.DAY):
        return kind, datetime.fromisoformat(t) if isinstance(t, str) else t
    return SEGMENT if kind == DESCRIPTION else kind, seq


def settled(conn: Connection) -> datetime:
    """这一刻以前开始的事务都提交了。行上记的时刻（now()）是写它的那个事务开始的时刻，提交得晚：这一刻以后的，可能有还看不到的。
    数据库自己收拾表的（autovacuum，一开几分钟）不写这些行，不算。"""
    return conn.execute("SELECT LEAST(now(), min(xact_start)) AS at FROM pg_stat_activity WHERE datname = current_database() AND backend_type = 'client backend'").fetchone()["at"]


def _reach(conn: Connection, names: list[str]) -> dict:
    """这几个投影器此刻做到哪儿为止。"""
    at = settled(conn)
    # 写好了、还没收进去的（projection_touches），也当还没看到
    r = conn.execute("SELECT (SELECT min(COALESCE(p.cursor_seq, 0)) FROM unnest(%s::text[]) n LEFT JOIN projections p ON p.name = n) AS seq,"
                     f" (SELECT min(w.at) FROM projection_touches t JOIN ({_WRITTEN}) w ON w.source_id = t.source_id AND w.t >= t.bucket AND w.t < t.bucket + %s"
                     "  WHERE t.name = ANY(%s)) AS at", (names, BUCKET, names)).fetchone()
    return {"seq": r["seq"], "at": min(x for x in (at, r["at"]) if x).isoformat()}


def _keep(conn: Connection, rest: list[dict], reached: int) -> tuple[list[dict], list[dict]]:
    """上次没放下的几件（rest）里还给得了的，和它们在检索里的那一篇（source_id、kind、ext_id、t）。检索投影器做到了 reached，过了它、检索里又没有的：
    彻底删了，或者有了新版本。还没走到的（正在从头重算）接着留。总结看写着总结的那张表：检索里的那一篇晚一步。"""
    refs = [ref(x["kind"], x["seq"], x["t"]) for x in rest]
    docs = conn.execute("SELECT DISTINCT source_id, kind, ext_id, record_seq, t_event AS t FROM search_docs WHERE kind <> ALL(%(sums)s) AND record_seq = ANY(%(seqs)s)"
                        " OR kind = ANY(%(sums)s) AND t_event = ANY(%(times)s)",
                        {"sums": [summary.HOUR, summary.DAY], "seqs": [x for _, x in refs if isinstance(x, int)], "times": [x for _, x in refs if isinstance(x, datetime)]}).fetchall()
    has = {ref(r["kind"], r["record_seq"], r["t"]): r for r in docs}
    written = {(summary.HOUR if r["level"] == "hour" else summary.DAY, r["t_start"]) for r in conn.execute(
        "SELECT level, t_start FROM screen_summaries WHERE summary IS NOT NULL AND t_start = ANY(%s)", ([x for _, x in refs if isinstance(x, datetime)],))}
    left = [x for x, k in zip(rest, refs) if k in has or (k in written if isinstance(k[1], datetime) else k[1] > reached)]
    return left, [has[k] for k in dict.fromkeys(refs) if k in has]


def fresh(conn: Connection, ids: list[str], now: datetime, last: datetime | None, every: timedelta, by_meaning: bool) -> Fresh:
    """清单里的一条这次看什么。ids：它的编号，和它改字以前的编号（heartbeat.line_ids）。last：上次看的时刻（heartbeat.last_checked）。
    没看过的、留底里没有 upto 的，照时间：从 last、一个周期以前看起。"""
    # 先看做到哪儿、再列有哪些：中间来的，这次、下次都算没看过，不会两次都漏
    upto = {**_reach(conn, ["search", "screen_segments", "events_calendar"]), "meaning": _reach(conn, ["vectors"]) if by_meaning else None}
    start = last or now - every
    audits = (" FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL AND payload->>'item_id' = ANY(%s) AND payload->>'error' IS NULL")
    whose = [SOURCE, AUDIT_CHECK, SERVER, ids]
    prev = conn.execute(f"SELECT payload->'upto' AS upto, payload->'left' AS rest{audits} ORDER BY t_event DESC, seq DESC LIMIT 1", whose).fetchone()
    before = prev and prev["upto"]
    rest, kept = _keep(conn, prev and prev["rest"] or [], upto["seq"])
    seen = [x for x in (before, before["meaning"]) if x] if before else []
    at = min((datetime.fromisoformat(x["at"]) for x in seen), default=None)
    # 按意思搜断了几天，那以后来的都再看一遍：那以后给过什么也得从那时查起
    given = {ref(x["kind"], x["seq"], x["t"]): a["upto"] for a in conn.execute(
        f"SELECT payload->'found' AS found, payload->'upto' AS upto{audits} AND t_event >= %s ORDER BY t_event, seq",
        [*whose, min(x for x in (start, at) if x) - BACK]) for x in a["found"]}
    rows = conn.execute(f"SELECT * FROM ({_DOCS}) x WHERE x.seq > %(seq)s OR x.at >= %(at)s OR %(seq)s::bigint IS NULL AND x.till >= %(start)s",
                        {"made": [*MADE, *OWN], "transcript": voice.TRANSCRIPT, "segment": SEGMENT, "hour": summary.HOUR, "day": summary.DAY,
                         "floor": start - BACK, "start": start, "seq": min((x["seq"] for x in seen), default=None), "at": at}).fetchall()

    def stale(r: dict) -> bool:
        """给它看过了，后来也没变：段里没有再来的帧，描述、总结、文字没有重写。"""
        k = ref(r["kind"], r["ref"], r["t"])
        if k not in given or r["kind"] not in MADE:
            return k in given
        u = given[k]
        return u is not None and (r["seq"] or 0) <= u["seq"] and (r["at"] is None or r["at"] < datetime.fromisoformat(u["at"]))

    rows = [r for r in rows if not stale(r)]
    docs = [(r["source_id"], kind, r["ext_id"] or summary.ext_id(r["t"])) for r in rows for kind in ([SEGMENT, DESCRIPTION] if r["kind"] == SEGMENT else [r["kind"]])]
    return Fresh(min([start, *(r["t"] for r in [*rows, *kept])]) if before else start, start, max(now, datetime.now(timezone.utc)), docs,
                 [(r["source_id"], r["kind"], r["ext_id"]) for r in kept], {ref(r["kind"], r["ref"], r["t"]) for r in rows}, upto,
                 min((r["seq"] - 1 for r in rows if r["seq"]), default=upto["seq"]), before, rest)
