"""屏幕片段：把连拍的屏幕帧（screen.frame）合成片段。

片段 = 同一块屏上，连续在同一个 App、同一个窗口、同一个网址里，前后两帧隔不到 60 秒的几帧；
另外片段不跨整 10 分钟（20:00、20:10……），一直开着同一个窗口时每 10 分钟一段。
每段的字是各帧的字按行去重：每行只留第一次出现的。

整 10 分钟是硬边界，所以每个 10 分钟可以单独重算：一帧新来、换了版本或被删，
就把它所在的 10 分钟从总账重新切一遍。用到片段的四个投影器各自这样做：
screen_segments（片段表，时间线用）、screen_descriptions（看图描述）、search（全文）、vectors（向量）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from psycopg import Cursor

from ..ingest import canonical, sha256_hex
from . import Ctx, Projector

FRAME = "screen.frame"
SEGMENT = "screen.segment"
MESSAGE = "screen.message"    # Screenpipe 从对话窗口解析出的一条消息（搬运器发的，见 docs/protocol.md）
GAP = timedelta(seconds=60)
BUCKET = timedelta(minutes=10)
SEGMENTER = "v1"  # 切法改了就改这个：三个投影器的指纹都变，一起清空重放
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def bucket_of(t: datetime) -> datetime:
    """t 所在的那个整 10 分钟的起点。"""
    return _EPOCH + (t - _EPOCH) // BUCKET * BUCKET


@dataclass
class Segment:
    source_id: str
    ext_id: str               # 第一帧的 ext_id
    display: str | None
    t_start: datetime
    t_end: datetime
    app: str | None
    window: str | None
    url: str | None
    frames: list[int] = field(default_factory=list)       # 每一帧在总账里的编号，按时间
    lines: dict[str, None] = field(default_factory=dict)  # 去重后的每行字，按第一次出现的顺序

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def doc(self) -> tuple[dict, str, str]:
        """给全文和向量用：（像一条记录的头，标题，正文）。seq 是第一帧，t_event 是开始时间；
        正文是 App、窗口、网址加上去重后的字。"""
        head = {"source_id": self.source_id, "kind": SEGMENT, "ext_id": self.ext_id,
                "seq": self.frames[0], "t_event": self.t_start}
        return head, "", "\n".join(x for x in (self.app, self.window, self.url, self.text) if x)


def indexed(rec: dict) -> bool:
    """全文和向量收不收这条记录。屏幕帧按片段收，消息去重后收；屏幕来源的其余种类
    （界面元素、界面事件、解析、对话标题、文档、MP4 段、显示器排布）只留在总账里。"""
    return rec["kind"] in (FRAME, MESSAGE) or not rec["kind"].startswith("screen.")


def message_doc(head: dict) -> tuple[dict, str, str] | None:
    """一条消息给全文和向量用：（像一条记录的头，标题，正文）。标题是对话的标题，正文是“谁：说了什么”和 App。
    ext_id 换成“App + 对话 + 谁 + 说了什么”的指纹：Screenpipe 每看一次对话窗口，看得见的消息各记一行，
    同一句话在总账里有很多条；检索里只留编号最小的那条（seq、t_event 都是它的）。没有正文的不收。"""
    p = head["payload"]
    if not _str(p.get("body")):
        return None
    said = f"{p['actor']}：{p['body']}" if p.get("actor") else p["body"]
    return ({**head, "ext_id": message_key(p)}, _str(p.get("conversation")) or "",
            "\n".join(x for x in (said, p.get("app") and f"app: {p['app']}") if x))


def _str(v) -> str | None:
    """不是字的（来源填错了形状）当没有：一帧、一条消息坏了，不带着同一个 10 分钟、同一句话的别的一起进不了检索。"""
    return v if isinstance(v, str) else None


class Said:
    """换了版本的消息说过的话：同一句话现在该由哪条记录占着检索里那一篇，要重新挑（全文、向量共用）。
    只有一个版本的消息不用：一条一条按编号来，先来的占着。"""

    def __init__(self) -> None:
        self._bodies: dict[tuple[str, str], str] = {}        # （来源，message_key）→ 正文

    def add_versions(self, cur: Cursor, seqs: list[int]) -> None:
        for r in cur.execute("SELECT source_id, payload FROM records WHERE seq = ANY(%s)", (seqs,)).fetchall():
            if _str(r["payload"].get("body")):
                self._bodies[(r["source_id"], message_key(r["payload"]))] = r["payload"]["body"]

    def take(self, cur: Cursor) -> tuple[list[tuple[str, str]], list[dict]]:
        """（要重新挑的那几句，现在还在说这几句的消息里各句编号最小的那条）。"""
        bodies, self._bodies = self._bodies, {}
        best: dict[tuple[str, str], dict] = {}
        for r in cur.execute(
                "SELECT r.* FROM records r WHERE r.kind = %s AND r.payload->>'body' = ANY(%s) AND NOT r.gone AND NOT EXISTS"
                " (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id"
                " AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq)) ORDER BY r.seq",
                (MESSAGE, list(set(bodies.values())))).fetchall() if bodies else []:
            k = (r["source_id"], message_key(r["payload"]))
            if k in bodies:
                best.setdefault(k, r)
        return sorted(bodies), list(best.values())

    def clear(self) -> None:
        self._bodies = {}


def message_key(p: dict) -> str:
    """一条消息在检索里的身份：App + 对话 + 谁 + 说了什么。"""
    return sha256_hex(canonical([p.get("app_id"), p.get("conversation"), p.get("actor"), p["body"]]))


def segments(cur: Cursor, source_id: str, start: datetime) -> list[Segment]:
    """从总账把这个来源在 [start, start + 10 分钟) 里的帧（当前版本、没删的）切成片段。"""
    frames = cur.execute(
        "SELECT r.seq, r.ext_id, r.t_event, r.payload FROM records r"
        " WHERE r.kind = %s AND r.source_id = %s AND r.t_event >= %s AND r.t_event < %s AND NOT r.gone"
        " AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind"
        "   AND n.ext_id = r.ext_id AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))"
        " ORDER BY r.t_event, r.seq", (FRAME, source_id, start, start + BUCKET)).fetchall()
    out: list[Segment] = []
    last: dict[str | None, Segment] = {}   # 每块屏正在接的那一段
    for f in frames:
        p = f["payload"]
        display = None if p.get("display") is None else str(p["display"])
        where = (_str(p.get("app")), _str(p.get("window")), _str(p.get("url")))
        s = last.get(display)
        if s is None or (s.app, s.window, s.url) != where or f["t_event"] - s.t_end > GAP:
            s = Segment(source_id, f["ext_id"], display, f["t_event"], f["t_event"], *where)
            last[display] = s
            out.append(s)
        s.t_end = f["t_event"]
        s.frames.append(f["seq"])
        for line in (_str(p.get("text")) or "").splitlines():
            line = line.strip()
            if line:
                s.lines.setdefault(line)
    return out


class Touched:
    """一批记录碰到了哪些 10 分钟：{(来源, 起点)}。"""

    def __init__(self) -> None:
        self._set: set[tuple[str, datetime]] = set()

    def add(self, rec: dict) -> None:
        self._set.add((rec["source_id"], bucket_of(rec["t_event"])))

    def add_bucket(self, source_id: str, start: datetime) -> None:
        self._set.add((source_id, start))

    def add_versions(self, cur: Cursor, seqs: list[int]) -> None:
        """一帧换了版本或被删：它以前的每个版本所在的 10 分钟都要重算。"""
        for r in cur.execute("SELECT source_id, t_event FROM records WHERE seq = ANY(%s)", (seqs,)).fetchall():
            self.add(r)

    def take(self) -> list[tuple[str, datetime]]:
        out, self._set = sorted(self._set), set()
        return out

    def clear(self) -> None:
        self._set = set()


class ScreenSegmentsProjector(Projector):
    """片段表：时间线和检索结果里“这段从几点到几点、哪些帧”从这里读。"""

    name = "screen_segments"
    version = 1
    tables = ("screen_segments",)

    def __init__(self) -> None:
        self._touched = Touched()

    def fingerprint(self, ctx: Ctx) -> str:
        return f"screen={SEGMENTER}"

    def wants(self, rec: dict) -> bool:
        return rec["kind"] == FRAME

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        self._touched.add_versions(cur, seqs)

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        self._touched.add(head)

    def flush(self, cur: Cursor, ctx: Ctx | None = None) -> None:
        for source_id, start in self._touched.take():
            cur.execute("DELETE FROM screen_segments WHERE source_id = %s AND t_start >= %s AND t_start < %s",
                        (source_id, start, start + BUCKET))
            segs = segments(cur, source_id, start)
            # 一帧的时间改到这个 10 分钟里来了，它自己那条还没轮到：它在原来那个 10 分钟里的一段先去掉
            cur.execute("DELETE FROM screen_segments WHERE source_id = %s AND ext_id = ANY(%s)", (source_id, [s.ext_id for s in segs]))
            cur.executemany(
                "INSERT INTO screen_segments (source_id, ext_id, display, t_start, t_end, app, window_name, url,"
                " frame_seqs, text) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(s.source_id, s.ext_id, s.display, s.t_start, s.t_end, s.app, s.window, s.url, s.frames, s.text)
                 for s in segs])

    def discard(self) -> None:
        self._touched.clear()
