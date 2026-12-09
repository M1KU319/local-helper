"""彻底删除和只删图（docs/删除.md）。

  local-helper erase range --from 时间 --to 时间 [--source 来源] [--app App] [--turns] [--execute]
  local-helper erase conversation --app App --title 对话标题 [--from …] [--to …] [--turns] [--execute]
  local-helper erase conversation --id 秘书的对话编号 [--execute]
  local-helper erase rules [--execute]      只删图的规则（docs/删除规则.md）现在跑一遍；常驻的投影器每天自己跑一次

不加 --execute 只预演：打出会删什么，什么都不改。时间不写时区按这台 Mac 的本地时间。

彻底删除一条记录 = 来源、种类、ext_id 一样的所有版本：
  · 总账里这几行留着（编号、时间、种类），内容清空：payload 换成 {}、内容指纹换掉、gone 标成 true，erased_by 记着是哪一次删的。
    这是“总账只增不改”唯一的例外，只在本人下令时发生。
  · 它们的文件（帧自带的图、界面元素、邮件原文……）没有别的记录在用的，从文件库删掉；指纹记进 erased_blobs，再送来不收。
  · 屏幕帧在 MP4 段里的那一格换成黑帧（video.black_frames），别的帧不动：段的新版本（同一个 ext_id）指向新文件，旧文件删掉；
    段里的帧全黑了就整段删。
  · 封存的原始批次里这几条记录的行去掉（重写那个文件）。
  · 记进 tombstones：再送来拒收（ingest.py）。
  · 总账里追加一条删除记录（ledger.erase）：谁、什么时候、范围、各删了多少，不含被删的内容。投影器看到它，把这些记录
    投影出来的东西清掉、重算（projections._forget）：全文、向量（连同向量缓存）、屏幕片段、看图描述、每小时和每天的总结、
    日记文件、事件、时间序列。
  · 按时间段删（不限 App、不限别的来源）时，Screenpipe 那边同一时间段也删（它的 /data/delete-range）；别的删法它那边最多还留 7 天。
只删图：帧的记录和字都留着，只删图（MP4 里换成黑帧、帧自带的图删掉），帧的各版本记下 image_erased_by。

文件的删除放在数据库提交以后（erase_files 记着要动哪些，中途断了下次接着做）。
"""

from __future__ import annotations

import getpass
import json
import logging
import re
import secrets
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import httpx
from psycopg import Connection, Cursor
from psycopg_pool import ConnectionPool

from . import ingest, video
from .blobstore import BlobStore, blob_key
from .ingest import ERASE, LEDGER_LOCK, sha256_hex
from .projections import Ctx, Projector, load_state, save_state
from .projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from .projections.screen import FRAME, MESSAGE, message_key
from .secretary import CONVERSATION as CHAT_CONVERSATION, MESSAGE as CHAT_MESSAGE, SOURCE as CHAT_SOURCE

log = logging.getLogger("local_helper.erase")

SOURCE, DEVICE = "local-helper", "dev_erase"     # 删除记录的来源；删除命令写记录用的设备（sql/011）
SCREEN = "mac:screen"
VIDEO, ELEMENTS, UI_EVENT, RUN, CONV, LAYOUT = (
    "screen.video", "screen.elements", "screen.ui_event", "screen.semantic_run", "screen.conversation",
    "screen.display_layout")
NOT_ITEMS = [FRAME, ELEMENTS, UI_EVENT, VIDEO, RUN, LAYOUT]   # 屏幕来源里不是“解析出的条目”（消息、对话、文档）的种类
KEEP_SOURCES = [CHAT_SOURCE, GW_SOURCE, SOURCE]   # 按时间段删不碰：秘书的对话和问答（--turns、erase conversation --id）、删除记录
SEGMENT_KINDS = ("screen.segment", "screen.description")
SUMMARY_SPAN = {"screen.hour": ("hour", timedelta(hours=1)), "screen.day": ("day", timedelta(days=1))}
DAILY = timedelta(days=1)
BY_RULES = "删除规则（常驻的投影器，每天一次）"


class NotConfigured(Exception):
    """少了哪项设置。"""


class RulesError(ValueError):
    """删除规则的文件有认不出的行。"""


# ───────────── 删什么 ─────────────

@dataclass(frozen=True)
class Rule:
    app: str
    days: int


@dataclass
class Scope:
    """删的范围。t_from、t_to：按记录发生的时间（t_event），前闭后开。"""
    t_from: datetime | None = None
    t_to: datetime | None = None
    source: str | None = None
    app: str | None = None
    title: str | None = None            # 屏幕上的一个对话（和 app 一起给）
    conversation: str | None = None     # 秘书的一个对话（编号）
    turns: bool = False                 # 引用过被删内容的问答也一并删
    rules: list[Rule] | None = None     # 只删图
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def describe(self) -> dict:
        """写进删除记录的范围：对话的标题只留指纹（标题本身就可能是要删的内容）。"""
        out: dict = {}
        if self.rules is not None:
            return {"rules": [{"app": r.app, "days": r.days} for r in self.rules], "now": self.now.isoformat()}
        for k, v in (("from", self.t_from), ("to", self.t_to)):
            if v:
                out[k] = v.isoformat()
        for k, v in (("source", self.source), ("app", self.app), ("conversation", self.conversation)):
            if v is not None:
                out[k] = v
        if self.title is not None:
            out["title_sha256"] = sha256_hex(self.title.encode("utf-8"))
        out["turns"] = self.turns
        return out


@dataclass
class Video:
    """一个 MP4 段（当前版本）：这次要换成黑帧的那几帧。whole：换完整段都黑了，整段删。"""
    head: dict
    seqs: list[int]            # 这一段的所有版本
    sha: str
    mime: str | None
    name: str | None
    black: set[int]            # 这次换成黑帧的（第几帧）
    frames: list[dict]         # 新版本的 payload.frames：换黑的记上 erased
    whole: bool

    @property
    def key(self) -> tuple:
        return self.head["seq"], frozenset(self.black)


@dataclass
class Plan:
    scope: Scope
    rows: list[dict] = field(default_factory=list)        # 要清空的总账行：被删的记录的所有版本
    frames: dict = field(default_factory=dict)            # 图要删的帧：（来源，ext_id）→ 时间
    image_rows: list[int] = field(default_factory=list)   # 只删图：图删了的帧的各版本
    attached: int = 0                                     # 帧自带的图（JPEG / WebP）有几张
    videos: list[Video] = field(default_factory=list)
    unlink: list[int] = field(default_factory=list)       # 这些行的文件引用（record_blobs）去掉
    files: list[dict] = field(default_factory=list)       # 从文件库删的文件：sha256、byte_size
    batches: list[dict] = field(default_factory=list)     # 要改写的封存批次
    segments: list[int] = field(default_factory=list)     # 受影响的屏幕片段的第一帧
    descriptions: int = 0
    summaries: dict = field(default_factory=dict)
    turns: list[str] = field(default_factory=list)        # 引用过被删内容的问答（gateway.turn 的 ext_id）
    reindex: list[int] = field(default_factory=list)
    screenpipe: dict = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.rows or self.image_rows or self.videos)


def _ids(rows) -> set[tuple[str, str, str]]:
    return {(r["source_id"], r["kind"], r["ext_id"]) for r in rows}


def _time(s: Scope) -> tuple[str, list]:
    sql, args = "", []
    if s.t_from:
        sql += " AND r.t_event >= %s"
        args.append(s.t_from)
    if s.t_to:
        sql += " AND r.t_event < %s"
        args.append(s.t_to)
    if s.source:
        sql += " AND r.source_id = %s"
        args.append(s.source)
    return sql, args


_BASE = "SELECT DISTINCT r.source_id, r.kind, r.ext_id FROM records r WHERE r.erased_by IS NULL"


def _elements(cur: Cursor, frames: set) -> set:
    """这些帧的界面元素（同一来源、同一个 ext_id 的 screen.elements）。"""
    if not frames:
        return set()
    return _ids(cur.execute(_BASE + " AND r.kind = %s AND (r.source_id, r.ext_id) IN"
                                    " (SELECT * FROM unnest(%s::text[], %s::text[]))",
                            (ELEMENTS, [f[0] for f in frames], [f[2] for f in frames])))


def _by_app(cur: Cursor, s: Scope) -> set:
    """一个 App 在这段时间里的：帧和它们的界面元素、界面事件、解析和解析出的条目（消息、对话、文档）。"""
    t, args = _time(s)
    base = _BASE + t
    frames = _ids(cur.execute(base + " AND r.kind = %s AND r.payload->>'app' = %s", [*args, FRAME, s.app]))
    out = frames | _elements(cur, frames)
    out |= _ids(cur.execute(base + " AND r.kind = %s AND r.payload->>'app_name' = %s", [*args, UI_EVENT, s.app]))
    out |= _ids(cur.execute(base + " AND r.kind LIKE 'screen.%%' AND (r.kind = %s OR r.kind <> ALL(%s))"
                                   " AND r.payload->>'app' = %s", [*args, RUN, NOT_ITEMS, s.app]))
    return out


def _screen_conversation(cur: Cursor, s: Scope) -> set:
    """屏幕上的一个对话（App + 标题）：对话本身、解析到它的那几次解析和解析出的全部条目（消息、输入框里的草稿……）、
    标题是这个对话的消息、显示着它的帧（窗口标题就是它，或者那一帧对上的是这几次解析）和这些帧的界面元素、界面事件。"""
    t, args = _time(s)
    base = _BASE + t
    convs = _ids(cur.execute(base + " AND r.kind = %s AND r.payload->>'title' = %s AND r.payload->>'app' = %s",
                             [*args, CONV, s.title, s.app]))
    runs = cur.execute("SELECT DISTINCT r.source_id, r.kind, r.ext_id, r.payload FROM records r"
                       " WHERE r.erased_by IS NULL AND r.kind = %s" + t +
                       " AND EXISTS (SELECT 1 FROM jsonb_array_elements(r.payload->'items') i WHERE i->>'item' = ANY(%s))",
                       [RUN, *args, [c[2] for c in convs]]).fetchall()
    items = {i["item"] for r in runs for i in r["payload"]["items"]} | {c[2] for c in convs}
    out = convs | _ids(runs)
    out |= _ids(cur.execute(base + " AND r.kind LIKE 'screen.%%' AND r.kind <> ALL(%s) AND (r.ext_id = ANY(%s)"
                                   " OR (r.kind = %s AND r.payload->>'conversation' = %s AND r.payload->>'app' = %s))",
                            [*args, NOT_ITEMS, list(items), MESSAGE, s.title, s.app]))
    # 帧对上的是哪次解析，记在它的界面元素里（Screenpipe 的 frames.semantic_run_id）
    shown = _ids(cur.execute(base + " AND r.kind = %s AND (r.payload->>'semantic_run_id')::bigint = ANY(%s)",
                             [*args, ELEMENTS, [r["payload"]["id"] for r in runs]]))
    frames = _ids(cur.execute(base + " AND r.kind = %s AND ((r.payload->>'app' = %s AND r.payload->>'window' = %s)"
                                     " OR r.ext_id = ANY(%s))", [*args, FRAME, s.app, s.title, [x[2] for x in shown]]))
    out |= frames | _elements(cur, frames)
    out |= _ids(cur.execute(base + " AND r.kind = %s AND (r.payload->>'frame_ext_id' = ANY(%s)"
                                   " OR (r.payload->>'app_name' = %s AND r.payload->>'window_title' = %s))",
                            [*args, UI_EVENT, [f[2] for f in frames], s.app, s.title]))
    return out


def _secretary_conversation(cur: Cursor, conversation: str) -> set:
    """秘书的一个对话：App 这层的记录（对话、你发的消息、主动消息、提醒……）和秘书网关的每一轮。"""
    return _ids(cur.execute(
        _BASE + " AND ((r.source_id = %s AND ((r.kind = %s AND r.ext_id = %s) OR r.payload->>'conversation_id' = %s))"
                " OR (r.source_id = %s AND r.kind = %s AND split_part(r.ext_id, '/', 1) = %s))",
        (CHAT_SOURCE, CHAT_CONVERSATION, conversation, conversation, GW_SOURCE, TURN, conversation)))


def _targets(cur: Cursor, s: Scope) -> set:
    """要彻底删的记录（来源、种类、ext_id）。"""
    if s.rules is not None:
        return set()
    if s.conversation is not None:
        return _secretary_conversation(cur, s.conversation)
    if s.title is not None:
        return _screen_conversation(cur, s)
    if s.app is not None:
        return _by_app(cur, s)
    t, args = _time(s)
    # MP4 段不按时间删：里面是一帧一帧的，删到的帧换成黑帧（_videos）
    return _ids(cur.execute(_BASE + " AND r.kind <> %s AND r.source_id <> ALL(%s)" + t, [VIDEO, KEEP_SOURCES, *args]))


def _rows(cur: Cursor, ids: set) -> list[dict]:
    """这些记录的所有版本。消息另带 payload（去重进检索要用）。"""
    if not ids:
        return []
    s, k, x = (list(v) for v in zip(*ids))
    return cur.execute(
        "SELECT r.seq, r.source_id, r.kind, r.ext_id, r.t_event, r.t_received, r.batch_sha256,"
        " octet_length(r.payload::text) AS size, CASE WHEN r.kind = %s THEN r.payload END AS message"
        " FROM records r JOIN unnest(%s::text[], %s::text[], %s::text[]) e(s, k, x)"
        " ON r.source_id = e.s AND r.kind = e.k AND r.ext_id = e.x ORDER BY r.seq", (MESSAGE, s, k, x)).fetchall()


def _rule_frames(cur: Cursor, s: Scope) -> dict:
    """只删图的规则挑出的帧：那个 App 的、过了天数的、有宽高（截了图的）、图还没删的。"""
    out = {}
    for rule in s.rules or []:
        for r in cur.execute("SELECT DISTINCT r.source_id, r.ext_id, r.t_event FROM records r WHERE r.kind = %s"
                             " AND r.payload->>'app' = %s AND r.t_event < %s AND r.payload->>'width' IS NOT NULL"
                             " AND NOT r.gone AND r.image_erased_by IS NULL",
                             (FRAME, rule.app, s.now - timedelta(days=rule.days))):
            out[(r["source_id"], r["ext_id"])] = r["t_event"]
    return out


def _videos(cur: Cursor, frames: dict) -> list[Video]:
    """这些帧在哪些 MP4 段里（按总账里段的当前版本，不等投影器）。"""
    out = []
    for source in {f[0] for f in frames}:
        times = [t for (src, _), t in frames.items() if src == source]
        for h in cur.execute(
                "SELECT DISTINCT ON (r.ext_id) r.* FROM records r WHERE r.source_id = %s AND r.kind = %s"
                " AND r.t_event <= %s AND coalesce(r.t_event_end, r.t_event) >= %s"
                " ORDER BY r.ext_id, r.t_captured DESC, r.seq DESC", (source, VIDEO, max(times), min(times))).fetchall():
            if h["gone"]:
                continue
            hit = {f["ext_id"] for f in h["payload"]["frames"] if not f.get("erased") and (source, f["ext_id"]) in frames}
            if not hit:
                continue
            new = [{**f, "erased": True} if f["ext_id"] in hit else f for f in h["payload"]["frames"]]
            b = cur.execute("SELECT sha256, mime, name FROM record_blobs WHERE record_seq = %s AND role = 'original'",
                            (h["seq"],)).fetchone()
            seqs = [r["seq"] for r in cur.execute("SELECT seq FROM records WHERE source_id = %s AND kind = %s"
                                                  " AND ext_id = %s", (source, VIDEO, h["ext_id"]))]
            out.append(Video(h, seqs, b["sha256"], b["mime"], b["name"],
                             {f["offset_index"] for f in new if f["ext_id"] in hit}, new, all(f.get("erased") for f in new)))
    return out


def _turns(cur: Cursor, seqs: set[int], frames: dict) -> list[str]:
    """引用过被删内容的问答（秘书网关的每一轮，当前版本的 found）：用到的记录被删了；用到的屏幕片段里有被删的帧；
    用到的那一小时、那一天的总结里有被删的帧。返回这些轮的 ext_id（对话/轮）。"""
    rows = cur.execute(
        "SELECT r.ext_id, r.payload->'found' AS found FROM records r WHERE r.source_id = %s AND r.kind = %s"
        " AND r.erased_by IS NULL AND r.payload ? 'found' AND NOT EXISTS (SELECT 1 FROM records n"
        " WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id"
        " AND (n.t_captured, n.seq) > (r.t_captured, r.seq))", (GW_SOURCE, TURN)).fetchall()
    found = [e for r in rows for e in r["found"]]
    if not found:
        return []
    segs = {s["frame_seqs"][0]: set(s["frame_seqs"]) for s in cur.execute(
        "SELECT frame_seqs FROM screen_segments WHERE frame_seqs[1] = ANY(%s)",
        ([e["seq"] for e in found if e["kind"] in SEGMENT_KINDS and e["seq"]],))}
    ends = {(s["level"], s["t_start"]): s["t_end"] for s in cur.execute(
        "SELECT level, t_start, t_end FROM screen_summaries WHERE t_start = ANY(%s)",
        ([datetime.fromisoformat(e["t"]) for e in found if e["kind"] in SUMMARY_SPAN],))}
    times = sorted(frames.values())

    def hit(e: dict) -> bool:
        if e["seq"] in seqs:
            return True
        if e["kind"] in SEGMENT_KINDS:
            return bool(segs.get(e["seq"], set()) & seqs)
        if e["kind"] in SUMMARY_SPAN:
            level, span = SUMMARY_SPAN[e["kind"]]
            start = datetime.fromisoformat(e["t"])
            i = bisect_left(times, start)
            return i < len(times) and times[i] < ends.get((level, start), start + span)
        return False

    return [r["ext_id"] for r in rows if any(hit(e) for e in r["found"])]


def _turn_ids(cur: Cursor, turns: list[str]) -> set:
    """这几轮问答：秘书网关的那一轮，和 App 里你发的那条消息（有的话）。"""
    out = {(GW_SOURCE, TURN, t) for t in turns}
    for t in turns:
        conversation, n = t.rsplit("/", 1)
        out |= _ids(cur.execute(_BASE + " AND r.source_id = %s AND r.kind = %s AND r.payload->>'conversation_id' = %s"
                                        " AND (r.payload->>'turn')::int = %s", (CHAT_SOURCE, CHAT_MESSAGE, conversation, int(n))))
    return out


def _reindex(cur: Cursor, rows: list[dict], ids: set) -> list[int]:
    """被删的消息里，同一句话（App、对话、谁、说了什么一样）还有没删的：每句挑最早的一条，投影器换它进检索。"""
    said = {(r["source_id"], message_key(r["message"])) for r in rows if r["message"] and r["message"].get("body")}
    if not said:
        return []
    best: dict[tuple, int] = {}
    for r in cur.execute(
            "SELECT r.seq, r.source_id, r.kind, r.ext_id, r.payload FROM records r WHERE r.kind = %s"
            " AND r.payload->>'body' = ANY(%s) AND NOT r.gone AND NOT EXISTS (SELECT 1 FROM records n"
            " WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id"
            " AND (n.t_captured, n.seq) > (r.t_captured, r.seq))",
            (MESSAGE, list({r["message"]["body"] for r in rows if r["message"] and r["message"].get("body")}))):
        k = (r["source_id"], message_key(r["payload"]))
        if k in said and (r["source_id"], r["kind"], r["ext_id"]) not in ids and r["seq"] < best.get(k, r["seq"] + 1):
            best[k] = r["seq"]
    return sorted(best.values())


def _screenpipe(s: Scope) -> dict:
    if s.rules is not None:
        return {"action": None, "note": "Screenpipe 只能按时间段删，不能按 App：那边的图最多还留 7 天"}
    if s.conversation is not None:
        return {"action": None, "note": "秘书的对话不在 Screenpipe 里"}
    if s.app is not None or s.title is not None:
        return {"action": None, "note": "Screenpipe 只能按时间段删，不能按 App、对话：那边最多还留 7 天"}
    if s.source not in (None, SCREEN):
        return {"action": None, "note": "不是屏幕记录"}
    # Screenpipe 按 BETWEEN 删（两头都算）：结束减 1 毫秒，和这边的前闭后开一样
    return {"action": "delete-range", "start": s.t_from.astimezone(timezone.utc).isoformat(),
            "end": (s.t_to - timedelta(milliseconds=1)).astimezone(timezone.utc).isoformat()}


def plan(conn: Connection, s: Scope) -> Plan:
    """算出会删什么。只读。"""
    cur = conn.cursor()
    p = Plan(s, screenpipe=_screenpipe(s))
    ids = _targets(cur, s)
    p.rows = _rows(cur, ids)
    seqs = {r["seq"] for r in p.rows}
    p.frames = {(r["source_id"], r["ext_id"]): r["t_event"] for r in p.rows if r["kind"] == FRAME}
    if s.rules is None:
        p.turns = _turns(cur, seqs, p.frames)
        if s.turns and p.turns:
            ids |= _turn_ids(cur, p.turns)
            p.rows = _rows(cur, ids)
    else:
        p.frames = _rule_frames(cur, s)
    p.videos = _videos(cur, p.frames)
    whole = {(v.head["source_id"], VIDEO, v.head["ext_id"]) for v in p.videos if v.whole}
    if whole:
        p.rows = _rows(cur, ids | whole)
    if s.rules is not None:
        attached = cur.execute(
            "SELECT r.seq, r.source_id, r.ext_id, EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq = r.seq) AS has"
            " FROM records r WHERE r.kind = %s AND (r.source_id, r.ext_id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
            (FRAME, [f[0] for f in p.frames], [f[1] for f in p.frames])).fetchall()
        p.attached = sum(r["has"] for r in attached)
        done = ({(r["source_id"], r["ext_id"]) for r in attached if r["has"]}
                | {(v.head["source_id"], f["ext_id"]) for v in p.videos for f in v.frames
                   if f["offset_index"] in v.black})
        p.frames = {k: t for k, t in p.frames.items() if k in done}     # 有图可删的才算
        p.image_rows = [r["seq"] for r in attached if (r["source_id"], r["ext_id"]) in done]
    else:
        p.attached = cur.execute("SELECT count(*) AS n FROM record_blobs b JOIN records r ON r.seq = b.record_seq"
                                 " WHERE r.kind = %s AND r.seq = ANY(%s)", (FRAME, [r["seq"] for r in p.rows])
                                 ).fetchone()["n"]
    p.unlink = sorted({r["seq"] for r in p.rows} | set(p.image_rows)
                      | {x for v in p.videos for x in v.seqs})
    shas = [r["sha256"] for r in cur.execute("SELECT DISTINCT sha256 FROM record_blobs WHERE record_seq = ANY(%s)",
                                             (p.unlink,))]
    p.files = cur.execute(
        "SELECT b.sha256, b.byte_size FROM blobs b WHERE b.sha256 = ANY(%s) AND NOT EXISTS (SELECT 1 FROM record_blobs rb"
        " WHERE rb.sha256 = b.sha256 AND rb.record_seq <> ALL(%s)) ORDER BY b.sha256", (shas, p.unlink)).fetchall()
    if p.rows:
        # 封存的批次：被删的行是从哪一批收的；另外，有重复行的批次（同一条记录又送来一遍）里也可能有它们
        p.batches = cur.execute(
            "SELECT batch_sha256, object_key, byte_size FROM batches WHERE batch_sha256 = ANY(%s)"
            " OR (new_records < record_count AND received_at >= %s) ORDER BY received_at",
            (list({r["batch_sha256"] for r in p.rows}), min(r["t_received"] for r in p.rows))).fetchall()
    if s.rules is None:
        frame_seqs = [r["seq"] for r in p.rows if r["kind"] == FRAME]
        p.segments = [r["first"] for r in cur.execute("SELECT frame_seqs[1] AS first FROM screen_segments"
                                                      " WHERE frame_seqs && %s::bigint[]", (frame_seqs,))]
        p.descriptions = cur.execute("SELECT count(*) AS n FROM screen_descriptions WHERE frame_seqs && %s::bigint[]",
                                     (frame_seqs,)).fetchone()["n"]
        p.summaries = {r["level"]: r["n"] for r in cur.execute(
            "SELECT level, count(*) AS n FROM screen_summaries s WHERE EXISTS (SELECT 1 FROM"
            " unnest(%s::text[], %s::timestamptz[]) f(src, t) WHERE f.src = s.source_id AND f.t >= s.t_start"
            " AND f.t < s.t_end) GROUP BY level", ([k[0] for k in p.frames], list(p.frames.values())))}
        p.reindex = _reindex(cur, p.rows, _ids(p.rows))
    return p


def report(p: Plan) -> dict:
    """会删（删了）多少：预演打出来的、删除记录里写的。不含被删的内容。"""
    heads = {(r["source_id"], r["kind"], r["ext_id"]): r["kind"] for r in p.rows}
    return {
        "mode": "images" if p.scope.rules is not None else "erase",
        "scope": p.scope.describe(),
        "records": dict(sorted(Counter(heads.values()).items())),
        "rows": len(p.rows),
        "ledger_bytes": sum(r["size"] for r in p.rows),
        "frames": len(p.frames),
        "images": p.attached,
        "videos": {"reencoded": sum(not v.whole for v in p.videos), "erased": sum(v.whole for v in p.videos),
                   "frames_blacked": sum(len(v.black) for v in p.videos)},
        "files": {"count": len(p.files), "bytes": sum(f["byte_size"] for f in p.files)},
        "batches": len(p.batches),
        "segments": len(p.segments),
        "descriptions": p.descriptions,
        "summaries": p.summaries,
        "turns": {"referencing": len(p.turns), "erased": len(p.turns) if p.scope.turns else 0},
        "reindex": p.reindex,
        "screenpipe": dict(p.screenpipe),
    }


# ───────────── 真删 ─────────────

def _ms(t: datetime) -> int:
    return round(t.timestamp() * 1000)


def _encode(store: BlobStore, v: Video) -> tuple[str, int]:
    """把这一段要删的帧换成黑帧，新文件先放进文件库（数据库提交前：失败了最多多一个没人引用的文件，里面没有删掉的帧）。"""
    mp4 = video.black_frames(store.get_bytes(blob_key(v.sha)), v.black)
    sha = sha256_hex(mp4)
    store.put_bytes(blob_key(sha), mp4)
    return sha, len(mp4)


def _write(conn: Connection, store: BlobStore, p: Plan, rep: dict, encoded: dict, by: str, max_bytes: int) -> int:
    """一个事务里（调用方拿着 LEDGER_LOCK）：MP4 段的新版本和删除记录写进总账，清空被删的行，去掉文件引用，
    记下要删的文件、要改写的批次、拒收名单。返回删除记录的编号。"""
    cur = conn.cursor()
    now = _ms(datetime.now(timezone.utc))
    lines = []
    for v in p.videos:
        if v.whole:
            continue
        sha, size = encoded.get(v.key) or _encode(store, v)
        cur.execute("INSERT INTO blobs (sha256, byte_size, mime) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    (sha, size, v.mime))
        h = v.head
        lines.append({"source": h["source_id"], "kind": VIDEO, "ext_id": h["ext_id"], "t_event_ms": _ms(h["t_event"]),
                      "t_event_end_ms": h["t_event_end"] and _ms(h["t_event_end"]), "tz_offset_min": h["tz_offset_min"],
                      "t_captured_ms": max(now, _ms(h["t_captured"]) + 1), "payload": {**h["payload"], "frames": v.frames},
                      "blobs": [{"sha256": sha, "role": "original", "mime": v.mime, "name": v.name}]})
    tz = int(datetime.now().astimezone().utcoffset().total_seconds() // 60)
    lines.append({"source": SOURCE, "kind": ERASE, "ext_id": f"{now}-{secrets.token_hex(4)}", "t_event_ms": now,
                  "t_captured_ms": now, "tz_offset_min": tz, "payload": {"by": by, **rep}})
    raw = b"".join(json.dumps(x, ensure_ascii=False).encode() + b"\n" for x in lines)
    seq = ingest.append_batch(conn, store, DEVICE, sha256_hex(raw), raw, max_bytes, local=True)["seqs"][-1]

    erased = [r["seq"] for r in p.rows]
    cur.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:' || seq, erased_by = %s"
                " WHERE seq = ANY(%s)", (seq, erased))
    cur.execute("UPDATE records SET image_erased_by = %s WHERE seq = ANY(%s)", (seq, p.image_rows))
    cur.execute("DELETE FROM record_blobs WHERE record_seq = ANY(%s)", (p.unlink,))
    files = [f["sha256"] for f in p.files]
    cur.execute("DELETE FROM blobs WHERE sha256 = ANY(%s)", (files,))
    cur.executemany("INSERT INTO erased_blobs (sha256, erase_seq) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    [(f, seq) for f in files])
    cur.executemany("INSERT INTO erase_files (key, erase_seq) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE"
                    " SET erase_seq = EXCLUDED.erase_seq, done_at = NULL",
                    [(k, seq) for k in [blob_key(f) for f in files] + [b["object_key"] for b in p.batches]])
    cur.executemany("INSERT INTO tombstones (source_id, kind, ext_id, erase_seq) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT DO NOTHING", [(*i, seq) for i in _ids(p.rows)])
    # 出错记录里可能抄着被删的字（比如模型答坏了的原话）
    cur.execute("DELETE FROM projection_errors WHERE record_seq = ANY(%s)", (erased + p.segments,))
    return seq


def finish_files(pool: ConnectionPool, store: BlobStore) -> int:
    """删除提交以后要动的文件（erase_files 里还没做的）：blobs/… 删掉；inbox/… 去掉拒收名单里的记录的行，重写。"""
    with pool.connection() as conn:
        keys = [r["key"] for r in conn.execute("SELECT key FROM erase_files WHERE done_at IS NULL ORDER BY key")]
    for key in keys:
        if key.startswith("inbox/"):
            raw = store.get_bytes(key)
            ids = [ingest.identity(r) for _, r in ingest.batch_lines(raw)[1] if r]
            with pool.connection() as conn:
                drop = _ids(conn.execute("SELECT source_id, kind, ext_id FROM tombstones WHERE (source_id, kind, ext_id) IN"
                                         " (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))",
                                         [list(x) for x in zip(*ids)] if ids else [[], [], []]))
            if drop:
                store.replace_bytes(key, ingest.strip_batch(raw, drop))
        else:
            store.delete(key)
        with pool.connection() as conn:
            conn.execute("UPDATE erase_files SET done_at = now() WHERE key = %s", (key,))
    return len(keys)


def execute(pool: ConnectionPool, store: BlobStore, s: Scope, *, by: str, screenpipe: httpx.Client | None,
            max_bytes: int = 64 * 1024 * 1024) -> dict:
    """真删。返回 report()，另加 seq（删除记录的编号；什么都没删是 None）。"""
    finish_files(pool, store)                 # 上次没做完的文件先做完
    with pool.connection() as conn:
        p = plan(conn, s)
    sp = p.screenpipe.get("action") == "delete-range"
    if p.empty and not sp:
        return {**report(p), "seq": None}
    # 重新编码慢（一段约 1 秒）：放在拿锁以前做；拿了锁再算一遍，对不上的那几段在锁里补做
    encoded = {v.key: _encode(store, v) for v in p.videos if not v.whole}
    result = None
    if sp:
        if screenpipe is None:
            raise NotConfigured("要删 Screenpipe 那边的同一时间段：在 .env 里设 SCREENPIPE_TOKEN（搬运器用的那个）")
        r = screenpipe.post("/data/delete-range", json={"start": p.screenpipe["start"], "end": p.screenpipe["end"]})
        r.raise_for_status()
        result = r.json()
    with pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        p = plan(conn, s)
        rep = report(p)
        if result is not None:
            rep["screenpipe"]["result"] = result
        seq = _write(conn, store, p, rep, encoded, by, max_bytes)
    finish_files(pool, store)
    log.info("删除记录 %d：%d 条记录、%d 帧的图、%d 个文件", seq, len({(r["source_id"], r["kind"], r["ext_id"])
                                                                for r in p.rows}), len(p.frames), len(p.files))
    return {**rep, "seq": seq}


# ───────────── 只删图的规则 ─────────────

RULES_TEMPLATE = """# 删除规则

后台（常驻的投影器）每天照这里做一次：某个 App 的截图过了几天，就把图删掉（MP4 里那几帧换成黑帧，帧自带的图删掉），
屏幕上的字、看图描述、每小时和每天的总结都留着。删了找不回来。做完在总账里记一条删除记录。

写法：在下面「## 只删图」里一行一条：`- App 名：过 30 天删图`。App 名照屏幕记录里的写（`/v1/segments` 里的 app）。
整行用 `%%` 包起来的不算（Obsidian 里也看不见）：下面的例子就是这样关掉的，去掉两头的 `%%` 就生效。
「## 只删图」里只能写这种行和空行；写错了那一天不删，错在 `local-helper status` 的 erase_rules 一项里。
先看会删多少：`local-helper erase rules`；马上删：`local-helper erase rules --execute`。说明见 docs/删除.md。

## 只删图

%% - WeChat：过 30 天删图 %%
"""

_RULE = re.compile(r"[-*+]\s+(?P<app>\S.*?)\s*[：:]\s*过\s*(?P<days>\d+)\s*天删图")


def load_rules(path: Path) -> list[Rule]:
    """读规则；文件不在就建一个只有写法说明和一条关掉的例子的（一条规则都没有）。认不出的行抛 RulesError。"""
    if not path.exists():
        path.write_text(RULES_TEMPLATE, encoding="utf-8")
        log.info("建了删除规则：%s", path)
    rules: list[Rule] = []
    inside = False
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if s.startswith("## "):
            inside = True
            continue
        if not inside or not s or (len(s) >= 4 and s.startswith("%%") and s.endswith("%%")):
            continue
        m = _RULE.fullmatch(s)
        if not m:
            raise RulesError(f"{path} 第 {n} 行认不出（要写成「- App 名：过 30 天删图」）：{s[:40]}")
        if int(m["days"]) < 1:
            raise RulesError(f"{path} 第 {n} 行：至少过 1 天")
        if any(r.app == m["app"] for r in rules):
            raise RulesError(f"{path} 第 {n} 行：{m['app']} 前面已经写过")
        rules.append(Rule(m["app"], int(m["days"])))
    return rules


class RulesJob:
    """后台活：每天照删除规则只删图一次（常驻的投影器进程里单开一个线程，挂在投影器 erase_rules 上）。
    状态（projections.state）：ran_at 上次跑的时间，rules 几条规则，erase_seq、frames 删除记录的编号和删了几帧的图。"""

    def __init__(self, pool: ConnectionPool, ctx: Ctx, projector: Projector,
                 clock: Callable[[], datetime] | None = None):
        self.pool, self.ctx, self.p = pool, ctx, projector
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def step(self) -> float:
        now = self.clock()
        with self.pool.connection() as conn:
            ran = load_state(conn, self.p.name).get("ran_at")
        if ran and now - datetime.fromisoformat(ran) < DAILY:
            return min(3600.0, (datetime.fromisoformat(ran) + DAILY - now).total_seconds())
        assert self.ctx.erase_rules is not None
        rules = load_rules(self.ctx.erase_rules)
        finish_files(self.pool, self.ctx.blobs)
        rep = execute(self.pool, self.ctx.blobs, Scope(rules=rules, now=now), by=BY_RULES, screenpipe=None) if rules else None
        with self.pool.connection() as conn:
            save_state(conn, self.p, {**load_state(conn, self.p.name), "ran_at": now.isoformat(), "rules": len(rules),
                                      "erase_seq": rep and rep["seq"], "frames": rep and rep["frames"]})
        return 3600.0


class EraseRulesProjector(Projector):
    """只删图的规则（docs/删除规则.md）：本身不投影任何东西，只带一个后台活（RulesJob）。
    没给规则文件（ctx.erase_rules，只有 local-helper project 给）时没有后台活。"""

    name = "erase_rules"
    version = 1

    def wants(self, rec: dict) -> bool:
        return False

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        pass

    def worker(self, pool: ConnectionPool, ctx: Ctx) -> Callable[[], float] | None:
        return RulesJob(pool, ctx, self).step if ctx.erase_rules is not None else None


# ───────────── 命令行 ─────────────

def local_time(v: str) -> datetime:
    """命令行里的时间：ISO 写法，不写时区按这台 Mac 的本地时间。"""
    t = datetime.fromisoformat(v)
    return t if t.tzinfo else t.astimezone()


def _mb(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


def text(rep: dict) -> str:
    """预演、删完打出来的话。"""
    sc, done = rep["scope"], rep.get("seq") is not None
    out = [f"已删除（删除记录 {rep['seq']}）：" if done else
           ("预演（什么都没改；加 --execute 才真删）：" if "seq" not in rep else "没有要删的。")]
    if rep["mode"] == "images":
        out.append("只删图，规则：" + ("、".join(f"{r['app']} 过 {r['days']} 天" for r in sc["rules"]) or "（没有规则，什么都不删）"))
    else:
        where = [f"{sc.get('from', '不限')} 到 {sc.get('to', '不限')}"]
        if "source" in sc:
            where.append(f"来源 {sc['source']}")
        if "app" in sc:
            where.append(f"App {sc['app']}")
        if "title_sha256" in sc:
            where.append("这个标题的对话")
        if "conversation" in sc:
            where.append(f"秘书的对话 {sc['conversation']}")
        out.append("范围：" + "，".join(where))
    recs = rep["records"]
    out.append(f"总账：清空 {sum(recs.values())} 条记录（{rep['rows']} 行，含旧版本），内容 {_mb(rep['ledger_bytes'])}"
               + ("：" + "、".join(f"{k} {n}" for k, n in recs.items()) if recs else ""))
    v = rep["videos"]
    out.append(f"图：{rep['frames']} 帧（MP4 里换成黑帧 {v['frames_blacked']} 帧：重新编码 {v['reencoded']} 段、"
               f"整段删 {v['erased']} 段；帧自带的图 {rep['images']} 张）")
    out.append(f"文件库：删 {rep['files']['count']} 个文件，共 {_mb(rep['files']['bytes'])}；改写封存的批次 {rep['batches']} 个")
    if rep["mode"] == "erase":
        s = rep["summaries"]
        out.append(f"投影：{rep['segments']} 个屏幕片段重切，{rep['descriptions']} 条看图描述重写；"
                   f"受影响的总结：小时 {s.get('hour', 0)} 条、天 {s.get('day', 0)} 条（常驻的投影器重写，日记跟着改）")
        t = rep["turns"]
        out.append(f"引用过这段内容的问答：{t['referencing']} 轮" +
                   ("（一并删掉）" if sc.get("turns") else ("（没动；加 --turns 一并删掉）" if t["referencing"] else "")))
    sp = rep["screenpipe"]
    if sp["action"] == "delete-range":
        out.append(f"Screenpipe：{'删了' if done else '会删'} {sp['start']} 到 {sp['end']} 的全部记录（它的 /data/delete-range）"
                   + (f"：{json.dumps(sp['result'], ensure_ascii=False)}" if sp.get("result") else ""))
    else:
        out.append(f"Screenpipe：{sp['note']}")
    out.append("删不掉：已经发给云端的（云端按它自己的规则留）")
    return "\n".join(out)


def cli(args, s, pool: ConnectionPool) -> str:
    """local-helper erase …（cli.py 解析好参数）。"""
    from .blobstore import make_blobstore

    if args.what == "rules":
        scope = Scope(rules=load_rules(Path(s.erase_rules)))
    elif args.what == "range":
        scope = Scope(local_time(args.t_from), local_time(args.t_to), args.source, args.app, turns=args.turns)
    else:
        scope = Scope(args.t_from and local_time(args.t_from), args.t_to and local_time(args.t_to), app=args.app,
                      title=args.title, conversation=args.id, turns=args.turns)
    if not args.execute:
        with pool.connection() as conn:
            return text(report(plan(conn, scope)))
    sp = (httpx.Client(base_url=s.screenpipe_url, timeout=600, headers={"Authorization": f"Bearer {s.screenpipe_token}"})
          if s.screenpipe_token else None)
    by = f"{'删除规则，' if args.what == 'rules' else ''}命令行（{getpass.getuser()}）"
    return text(execute(pool, make_blobstore(s), scope, by=by, screenpipe=sp, max_bytes=s.max_batch_bytes))
