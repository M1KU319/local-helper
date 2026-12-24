"""彻底删除和只删图（docs/删除.md）。

  local-helper erase range --from 时间 --to 时间 [--source 来源] [--app App] [--turns] [--execute]
  local-helper erase conversation --app App --title 对话标题 [--from …] [--to …] [--turns] [--execute]
  local-helper erase conversation --id 秘书的对话编号 [--execute]
  local-helper erase errand 办的那件事的编号 [--turns] [--execute]
  local-helper erase rules [--execute]      只删图的规则（docs/删除规则.md）现在跑一遍；常驻的投影器每天自己跑一次

不加 --execute 只预演：打出会删什么，什么都不改。时间不写时区按这台 Mac 的本地时间。

删的是“时间窗 × 条件”，这个窗一直有效：
  · 一段时间（可再限定来源、App）、屏幕上的一个对话：只删 t_event 落在窗里、符合条件的那几版；窗外的版本不动，以后窗外的新版本照收。
    没写结束时间，窗到下令那一刻为止。窗和条件记进 erase_scopes；以后收件时这一批里有落在窗里的，同一个事务里对这个窗再跑一遍
    同一个删除计划（rerun）：同一条再送来的、删的时候还没搬进来的（界面元素、事件、消息、晚到的 MP4、最近几十秒的帧）都补删。
  · 秘书的一个对话（--id）、引用过被删内容的问答（--turns）：按身份删（所有版本），记进 tombstones，以后再送来拒收。
  · 办的一件事（./do，errand）：按编号删，或者时间窗碰到它的任何一条，都整件删（_errand_all）：提交前的清单、每一格的依据里
    互相抄着填的值和他说的话，删一部分删不干净。由它写出来的决定、更正、留底、检索里的那一篇一起删。
  · 从被删的东西建出来的提醒，后来在别处的对话里改过、问过的那几轮：算“用到了被删的内容”，带 --turns 跟着删；留着的，
    本机写的备注、留底里提到这些提醒的字擦掉（_scrub：写一个擦掉以后的新版本，旧版本清空），他说的话和回答不动。
删掉的行：编号、时间、来源、种类、ext_id 留着，内容清空（payload 换成 {}、内容指纹换掉、gone 是 true），erased_by 是删除记录的编号。
这是“总账只增不改”唯一的例外。各处的“当前版本”都不算删掉的版本。
  · 文件（帧自带的图、界面元素、邮件原文……）没有别的记录在用的，从文件库删掉，指纹记进 erased_blobs：又传回来、没人引用的，
    收件时扫掉（sweep）；又被新记录正常用上的，从名单里去掉。
  · 屏幕帧在 MP4 段里的那一格换成黑帧（video.black_frames），别的帧不动：段写新版本（同一个 ext_id）指向新文件；
    旧文件等新文件确实放进文件库、投影器 screen_video 跟过这条删除记录再删。段里的帧全黑了就整段删。
  · 封存的批次里去掉它们的行。总账里追加一条删除记录（ledger.erase）；投影器看到它就清掉、重算（projections._forget）。
  · 按时间段删（不限 App、来源不限或是 mac:screen）时，Screenpipe 那边同一段也删（/data/delete-range，local_only）。
只删图：帧的记录和字都留着，只删图，帧的各版本记下 image_erased_by。

文件：新编出来的 MP4 先放文件库的 tmp/，数据库提交以后才放进去；要删的、要放的记在 erase_files，提交以后做，
中途断了常驻的投影器下次醒来（一分钟内）接着做（finish_files）。临时文件用不了：从原文件再编一份（_redo）。
“秘书”这个固定的对话（INBOX）只清空，不会没有。
"""

from __future__ import annotations

import getpass
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
from bisect import bisect_left
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import httpx
from psycopg import Connection, Cursor
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import ingest, video
from .blobstore import BlobStore, blob_key
from .config import ROOT
from .ingest import ERASE, LEDGER_LOCK, identity, sha256_hex
from .projections import Ctx, Projector, errand, load_state, save_state
from .projections.gateway_codes import SOURCE as GW_SOURCE, TURN
from .projections.screen import FRAME, MESSAGE, message_key
from .secretary import (AUDIT_ASKED, AUDIT_CHECK, AUDIT_CORRECT, AUDIT_FOLLOWUP, AUDIT_INFERRED, AUDIT_LEARN, AUDIT_MEMO,
                        AUDIT_REMEMBER, CONVERSATION as CHAT_CONVERSATION, CORRECTION, DECISION, FACT, HABIT, INBOX, LEARN,
                        MESSAGE as CHAT_MESSAGE, PROACTIVE, PUSH_SENT, REMINDER, SOURCE as CHAT_SOURCE, VOICE_MEMO, memory)
from .projections import name_scan, summary
from .projections.screen import BUCKET, bucket_of
from .projections.describe import ScreenDescriptionsProjector
from .projections.screen import ScreenSegmentsProjector
from .projections.search import BUCKET_DOCS

log = logging.getLogger("local_helper.erase")

SOURCE, DEVICE = "local-helper", "dev_erase"     # 删除记录的来源；删除写记录用的设备（sql/011）
SCREEN = "mac:screen"
VIDEO, ELEMENTS, UI_EVENT, RUN, CONV, LAYOUT = (
    "screen.video", "screen.elements", "screen.ui_event", "screen.semantic_run", "screen.conversation",
    "screen.display_layout")
NOT_ITEMS = [FRAME, ELEMENTS, UI_EVENT, VIDEO, RUN, LAYOUT]   # 屏幕来源里不是“解析出的条目”（消息、对话、文档）的种类
ITEMS = [MESSAGE, CONV, "screen.document"]                    # 解析出的条目里常见的几种（清标题时认它们到了没有）
KEEP_SOURCES = [CHAT_SOURCE, GW_SOURCE, SOURCE]   # 按时间窗删不碰：秘书的对话和问答（--turns、--id）、删除记录本身
SEGMENT_KINDS = ("screen.segment", "screen.description")
SUMMARY_SPAN = {"screen.hour": ("hour", timedelta(hours=1)), "screen.day": ("day", timedelta(days=1))}
LINK_NEAR = timedelta(minutes=2)    # 指向被删帧的界面事件，在窗前后这么久以内的都找（事件和帧的时间差不多）
PARSE_SLACK = timedelta(minutes=2)  # Screenpipe 截图以后才解析：一次解析建得比挂着它的第一帧晚，最多算这么久
ITEM_SLACK = timedelta(seconds=10)  # 解析出的条目和那次解析是同一个事务建的：时间差不过这么久
MARGIN = timedelta(minutes=10)      # 收件时补删只看这一批前后这么久：晚到的东西和它连着的帧、解析都在这里面
DAILY, RETRY, TICK = timedelta(days=1), timedelta(hours=1), 60.0
TMP_AGE = timedelta(hours=6)        # tmp/ 里删除留下的临时文件放了这么久还没人认领：删
MAX_BYTES = 64 * 1024 * 1024        # 删除自己写的一批（删除记录、MP4 段的新版本）最多多少字节
BY_RULES, BY_INGEST = "删除规则（常驻的投影器，每天一次）", "收件时补删"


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
    """删的范围。t_from、t_to：按记录发生的时间（t_event），前闭后开；t_to 不写是下令那一刻（now）。"""
    t_from: datetime | None = None
    t_to: datetime | None = None
    source: str | None = None
    app: str | None = None
    title: str | None = None            # 屏幕上的一个对话的标题（和 app 一起给）
    conversation: str | None = None     # 秘书的一个对话（编号）
    memory: str | None = None           # 秘书记住的一条（编号 f12、h3）
    errand: str | None = None           # 办的一件事（编号 2026-12-20-153012）
    turns: bool = False                 # 引用过被删内容的问答也一并删
    rules: list[Rule] | None = None     # 只删图
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    chat: bool = False                  # 屏幕上的一个对话（标题清空以后也还是）
    seq: int | None = None              # 收件时补删：这个窗是哪一次删除定下的（erase_scopes）
    runs: list[int] = field(default_factory=list)    # 这个窗已有的删除记录（下令那次和补删的）
    links: dict = field(default_factory=dict)        # 屏幕上的对话：认出的解析 {"runs": [[Screenpipe 的编号, 毫秒时间]]}
    since: datetime | None = None       # 调 Screenpipe 的 delete-range 以前的时刻（_late）

    def __post_init__(self) -> None:
        self.chat = self.chat or self.title is not None

    @property
    def windowed(self) -> bool:
        """按时间窗加条件删的：窗一直有效，以后送来的也补删。"""
        return self.rules is None and self.conversation is None and self.memory is None and self.errand is None

    @property
    def end(self) -> datetime:
        return self.t_to or self.now

    def check(self) -> None:
        """参数写错直接报错。"""
        for name, v in (("--source", self.source), ("--app", self.app), ("--title", self.title), ("--id", self.conversation)):
            if v is not None and not v.strip():
                raise ValueError(f"{name} 是空的")
        if self.title is not None and self.app is None:
            raise ValueError("--title 要和 --app 一起给")
        if self.memory is not None and not re.fullmatch(r"[fh][0-9]{1,9}", self.memory):
            raise ValueError(f"记住的事的编号是 f12、h3 这样的：{self.memory}")
        if self.errand is not None and not re.fullmatch(r"[0-9-]{1,40}", self.errand):
            raise ValueError(f"办的事的编号是 2026-12-20-153012 这样的：{self.errand}")
        if self.t_to and self.t_to > self.now:
            raise ValueError("结束时间在将来：只能删已经发生的")
        if self.t_from and self.t_from >= self.end:
            raise ValueError("开始时间要早于结束时间")

    def describe(self) -> dict:
        """写进删除记录的范围。对话的标题不记（标题本身就可能是要删的内容，算个指纹也对得上）。"""
        if self.rules is not None:
            return {"rules": [{"app": r.app, "days": r.days} for r in self.rules], "now": self.now.isoformat()}
        if self.conversation is not None:
            return {"conversation": self.conversation}
        if self.memory is not None:
            return {"memory": self.memory}
        if self.errand is not None:
            return {"errand": self.errand, "turns": self.turns}
        out: dict = {"from": self.t_from and self.t_from.isoformat(), "to": self.end.isoformat()}
        for k, v in (("source", self.source), ("app", self.app)):
            if v is not None:
                out[k] = v
        if self.chat:
            out["chat"] = True          # 屏幕上的一个对话
        if self.seq is not None:
            out["scope"] = self.seq     # 补删：是哪一次删除的窗
        else:
            out["turns"] = self.turns
        return out

    @classmethod
    def from_row(cls, r: dict) -> "Scope":
        return cls(r["t_from"], r["t_to"], r["source"], r["app"], r["title"], now=r["t_to"], chat=r["chat"],
                   seq=r["erase_seq"], runs=list(r["runs"]), links=dict(r["links"]))


@dataclass
class Video:
    """一个 MP4 段（当前版本）：这次要换成黑帧的那几帧。whole：换完整段都黑了，整段删。"""
    head: dict
    seqs: list[int]            # 这一段的所有版本
    sha: str
    mime: str | None
    name: str | None
    black: set[int]
    frames: list[dict]         # 新版本的 payload.frames：换黑的记上 erased
    whole: bool

    @property
    def key(self) -> tuple:
        return self.head["seq"], frozenset(self.black)


@dataclass
class Plan:
    scope: Scope
    rows: list[dict] = field(default_factory=list)        # 要清空的行
    identity: set = field(default_factory=set)            # 按身份删的（拒收名单）：秘书的对话、问答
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
    turns: dict = field(default_factory=lambda: {"referencing": 0, "later": 0, "checks": 0})
    reindex: list[int] = field(default_factory=list)
    transcripts: int = 0                                  # 口述备忘的文字（voice_transcripts 的行）
    names: int = 0                                        # 扫名字的字（name_texts 的行，projections/name_scan.py）
    memory: dict = field(default_factory=lambda: {"gone": [], "kept": []})   # 记住的事：一版不剩的、还剩你亲手改的版本的
    said: list = field(default_factory=list)              # 删一条记住的事：它是在哪个对话哪一轮（办哪件事时）说的（那句话不跟着删）
    errands: list = field(default_factory=list)           # 办的事：删了哪几件（整件）
    scrub: list = field(default_factory=list)             # 留着、只擦掉几个字的记录：（写它的设备，擦掉以后的新版本）
    learned: list = field(default_factory=list)           # 删对话：从这里的改动学来的习惯的编号（不跟着删）
    links: dict = field(default_factory=dict)             # 屏幕上的对话：这次认出的解析（存进 erase_scopes）
    screenpipe: dict = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.rows or self.image_rows or self.videos)

    @property
    def scrubbed(self) -> set[tuple[str, str, str]]:
        return {(x["source"], x["kind"], x["ext_id"]) for _, x in self.scrub}


def _ids(rows) -> set[tuple[str, str, str]]:
    return {(r["source_id"], r["kind"], r["ext_id"]) for r in rows}


def _time(s: Scope) -> tuple[str, list]:
    sql, args = " AND r.t_event < %s", [s.end]
    if s.t_from:
        sql += " AND r.t_event >= %s"
        args.append(s.t_from)
    if s.source:
        sql += " AND r.source_id = %s"
        args.append(s.source)
    return sql, args


def _window(cur: Cursor, s: Scope) -> tuple[set[int], dict]:
    """窗里、符合条件、还没删的行（只是这几版）；屏幕上的对话另给认出的解析。"""
    t, args = _time(s)

    def sel(where: str, a: list) -> set[int]:
        return {r["seq"] for r in cur.execute(f"SELECT r.seq FROM records r WHERE r.erased_by IS NULL{t} AND {where}",
                                              [*args, *a])}

    links: dict = {}
    if s.chat:
        seqs, links = _chat(cur, s, sel)
    elif s.app is not None:
        seqs = (sel("r.kind = %s AND r.payload->>'app' = %s", [FRAME, s.app])
                | sel("r.kind = %s AND r.payload->>'app_name' = %s", [UI_EVENT, s.app])
                | sel("r.kind LIKE 'screen.%%' AND (r.kind = %s OR r.kind <> ALL(%s)) AND r.payload->>'app' = %s",
                      [RUN, NOT_ITEMS, s.app]))
    else:   # MP4 段不按时间删：里面是一帧一帧的，删到的帧换成黑帧（_videos）
        seqs = sel("r.kind <> %s AND r.source_id <> ALL(%s)", [VIDEO, KEEP_SOURCES])
    if s.runs:   # 这个窗以前删过的记录，窗里的版本又送来了
        seqs |= sel("EXISTS (SELECT 1 FROM records e WHERE e.erased_by = ANY(%s) AND e.source_id = r.source_id"
                    " AND e.kind = r.kind AND e.ext_id = r.ext_id)", [s.runs])
    # 被删的帧（这次的和这个窗以前删的）的界面元素、指向它的界面事件：不管条件，一起删
    frames = {(r["source_id"], r["ext_id"]) for r in cur.execute(
        f"SELECT r.source_id, r.ext_id FROM records r WHERE r.kind = %s{t} AND (r.seq = ANY(%s) OR r.erased_by = ANY(%s))",
        [FRAME, *args, list(seqs), s.runs])}
    if frames:
        src, ext = [f[0] for f in frames], [f[1] for f in frames]
        seqs |= {r["seq"] for r in cur.execute(
            "SELECT r.seq FROM records r JOIN unnest(%s::text[], %s::text[]) f(s, x) ON r.source_id = f.s AND r.ext_id = f.x"
            " WHERE r.kind = %s AND r.erased_by IS NULL", (src, ext, ELEMENTS))}
        lo = (s.t_from or min(r["t_event"] for r in cur.execute(
            "SELECT r.t_event FROM records r JOIN unnest(%s::text[], %s::text[]) f(s, x) ON r.source_id = f.s"
            " AND r.ext_id = f.x WHERE r.kind = %s", (src, ext, FRAME))))
        seqs |= {r["seq"] for r in cur.execute(
            "SELECT r.seq FROM records r WHERE r.kind = %s AND r.erased_by IS NULL AND r.t_event >= %s AND r.t_event < %s"
            " AND (r.source_id, r.payload->>'frame_ext_id') IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
            (UI_EVENT, lo - LINK_NEAR, s.end + LINK_NEAR, src, ext))}
    return seqs, links


def _chat(cur: Cursor, s: Scope, sel: Callable[[str, list], set[int]]) -> tuple[set[int], dict]:
    """屏幕上的一个对话（App + 标题）：对话条目、解析到它的那几次解析和解析出的全部条目（消息、输入框里的草稿……）、
    标题是它的消息、显示着它的帧和这些帧的界面元素、事件。

    帧怎么认（Screenpipe 0.4.58：同一个 App、界面结构一样的画面不再新建解析，新帧挂到原来那次解析上，
    所以画面不动时后来的帧挂着的可能是很久以前建的解析）：窗口标题就是它；或者帧（App 一样）挂着的 Screenpipe 解析编号，
    在同一个编号的各次解析里，取建得不晚于这一帧（留 PARSE_SLACK：解析在截图之后才建）的最近一次，是这个对话的。
    这样 Screenpipe 的库重建以后编号从头数、撞上了，也认得开。
    条目怎么认：它第一次出现的那次解析（run_id）是这个对话的，并且两者时间贴近（同一个事务建的，ITEM_SLACK 以内）。
    标题清空以后（clear_titles）只靠以前认出的条目和解析认。"""
    a, title = s.app, s.title
    t, args = _time(s)
    convs = sel("r.kind = %s AND r.payload->>'title' = %s AND r.payload->>'app' = %s", [CONV, title, a]) if title else set()
    fps = [r["ext_id"] for r in cur.execute("SELECT ext_id FROM records WHERE kind = %s AND (seq = ANY(%s) OR erased_by = ANY(%s))",
                                            (CONV, list(convs), s.runs))]
    runs = cur.execute(
        f"SELECT r.seq, r.t_event, r.payload FROM records r WHERE r.erased_by IS NULL{t} AND r.kind = %s"
        " AND EXISTS (SELECT 1 FROM jsonb_array_elements(r.payload->'items') i WHERE i->>'item' = ANY(%s))",
        [*args, RUN, fps]).fetchall()
    known = {(int(i), int(ms)) for i, ms in s.links.get("runs", [])}
    known |= {(int(r["payload"]["id"]), round(r["t_event"].timestamp() * 1000)) for r in runs}
    ids, mss = [i for i, _ in sorted(known)], [ms for _, ms in sorted(known)]
    # 同一个编号、不是这个对话的别的解析（比如 Screenpipe 的库重建以后编号撞上的）
    others = cur.execute(   # 种类直接写在语句里：才用得上 records_semantic_run_id（sql/013）
        f"SELECT (r.payload->>'id')::bigint AS id, r.t_event FROM records r WHERE r.kind = '{RUN}' AND r.erased_by IS NULL"
        " AND (r.payload->>'id')::bigint = ANY(%s) AND r.seq <> ALL(%s)", (ids, [r["seq"] for r in runs])).fetchall()
    o_ids, o_mss = [r["id"] for r in others], [round(r["t_event"].timestamp() * 1000) for r in others]
    items = {i["item"] for r in runs for i in r["payload"]["items"]}
    seqs = convs | {r["seq"] for r in runs}
    seqs |= sel("r.kind LIKE 'screen.%%' AND r.kind <> ALL(%s) AND (r.ext_id = ANY(%s)"
                " OR (r.payload->>'app' = %s AND EXISTS (SELECT 1 FROM unnest(%s::bigint[], %s::bigint[]) l(id, ms)"
                "   WHERE (r.payload->>'run_id')::bigint = l.id AND abs(extract(epoch FROM r.t_event) * 1000 - l.ms) <= %s))"
                + (" OR (r.kind = %s AND r.payload->>'conversation' = %s AND r.payload->>'app' = %s))" if title else ")"),
                [NOT_ITEMS, list(items), a, ids, mss, ITEM_SLACK.total_seconds() * 1000,
                 *([MESSAGE, title, a] if title else [])])
    frame_ms = "extract(epoch FROM r.t_event) * 1000 + %s"
    linked = (" OR EXISTS (SELECT 1 FROM records e JOIN unnest(%s::bigint[], %s::bigint[]) l(id, ms)"
              " ON (e.payload->>'semantic_run_id')::bigint = l.id WHERE e.kind = 'screen.elements' AND e.source_id = r.source_id"
              f" AND e.ext_id = r.ext_id AND l.ms <= {frame_ms}"
              " AND NOT EXISTS (SELECT 1 FROM unnest(%s::bigint[], %s::bigint[]) o(id, ms)"
              f"   WHERE o.id = l.id AND o.ms > l.ms AND o.ms <= {frame_ms}))")
    slack = PARSE_SLACK.total_seconds() * 1000
    seqs |= sel("r.kind = %s AND r.payload->>'app' = %s AND (" + ("r.payload->>'window' = %s" if title else "FALSE") + linked + ")",
                [FRAME, a, *([title] if title else []), ids, mss, slack, o_ids, o_mss, slack])
    return seqs, {"runs": sorted([i, ms] for i, ms in known)}


def _secretary_conversation(cur: Cursor, conversation: str) -> set:
    """秘书的一个对话：App 这层的记录（对话、你发的消息、主动消息、提醒、替你定的事）、秘书网关的每一轮、筛提醒和跟进的留底，
    这些消息的推送记录，和发出这里主动消息的看清单留底。
    “秘书”这个固定的对话（INBOX）只清空、不会没有：它自己那条 chat.conversation 不删、不进拒收名单，
    删的是到下令那一刻为止的内容；之后主动消息照常发进来，你也照常能往里发。"""
    return _conversation_items(cur, conversation) - {(CHAT_SOURCE, CHAT_CONVERSATION, INBOX)}


def _conversation_items(cur: Cursor, conversation: str) -> set:
    ids = _ids(cur.execute(
        "SELECT DISTINCT r.source_id, r.kind, r.ext_id FROM records r WHERE r.erased_by IS NULL AND ("
        " (r.source_id = %s AND ((r.kind = %s AND r.ext_id = %s) OR r.payload->>'conversation_id' = %s"
        "   OR (r.kind = ANY(%s) AND r.payload->>'conversation' = %s)"
        "   OR (r.kind = %s AND r.payload->'where'->>'conversation_id' = %s)))"
        " OR (r.source_id = %s AND r.kind = %s AND split_part(r.ext_id, '/', 1) = %s))",
        (CHAT_SOURCE, CHAT_CONVERSATION, conversation, conversation,
         [AUDIT_ASKED, AUDIT_INFERRED, AUDIT_FOLLOWUP, AUDIT_REMEMBER, AUDIT_CORRECT],
         conversation, CORRECTION, conversation, GW_SOURCE, TURN, conversation)))
    said = [i[2] for i in ids if i[1] in (PROACTIVE, TURN)]      # 主动消息的编号、回答的编号（对话/轮）
    return ids | _pushes(cur, said) | _ids(cur.execute(
        "SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = %s"
        " AND payload->>'message_id' = ANY(%s)", (CHAT_SOURCE, AUDIT_CHECK, said)))


def _pushes(cur: Cursor, message_ids: list[str]) -> set:
    """这些消息的推送记录（推送里带着消息的摘要）。"""
    return _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = %s AND payload->>'message_id' = ANY(%s)", (CHAT_SOURCE, PUSH_SENT, message_ids)))


_TURN_NO = "CASE WHEN split_part(r.ext_id, '/', 2) ~ '^[0-9]+$' THEN split_part(r.ext_id, '/', 2)::int END"   # 「对话/轮」的轮


def _turns_from(cur: Cursor, conversation: str, first: int) -> set:
    """这个对话从第 first 轮起的每一轮：秘书网关的那一轮、你发的那句、那一轮建的提醒和它们的跟进、主动消息、留底、推送，
    这几轮和这些提醒的决定记录、更正记录（在这几轮里说的改动也算）、问过的名字（secretary/names.py，问的那条消息见
    _followers）。第 1 轮也在内：整个对话（标题就是第一句话）。"""
    if first <= 1:
        return _secretary_conversation(cur, conversation)
    ids = _ids(cur.execute(
        "SELECT DISTINCT r.source_id, r.kind, r.ext_id FROM records r WHERE r.erased_by IS NULL AND ("
        f" (r.source_id = %s AND r.kind = %s AND split_part(r.ext_id, '/', 1) = %s AND {_TURN_NO} >= %s)"
        " OR (r.source_id = %s AND r.kind = ANY(%s) AND r.payload->>'conversation_id' = %s AND (r.payload->>'turn')::int >= %s)"
        " OR (r.source_id = %s AND r.kind = %s AND r.payload->'where'->>'conversation_id' = %s"
        "     AND (r.payload->'where'->>'turn')::int >= %s)"
        " OR (r.source_id = %s AND r.kind = ANY(%s) AND split_part(r.ext_id, '/', 1) = %s"
        f"     AND {_TURN_NO} >= %s))",
        (GW_SOURCE, TURN, conversation, first, CHAT_SOURCE, [CHAT_MESSAGE, REMINDER, DECISION, CORRECTION, LEARN], conversation,
         first, CHAT_SOURCE, CORRECTION, conversation, first,
         CHAT_SOURCE, [AUDIT_ASKED, AUDIT_INFERRED, AUDIT_REMEMBER, AUDIT_CORRECT], conversation, first)))
    reminders = [i[2] for i in ids if i[1] == REMINDER]
    ids |= _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = ANY(%s) AND payload->>'reminder_id' = ANY(%s)",
                            (CHAT_SOURCE, [AUDIT_FOLLOWUP, PROACTIVE, DECISION, CORRECTION], reminders)))
    return ids | _pushes(cur, [i[2] for i in ids if i[1] in (PROACTIVE, TURN)])


def _touched(cur: Cursor, ids: set) -> set[tuple[str, int]]:
    """要删的提醒（ids 里的）后来在哪几轮对话里改过、问过：在对话里改的更正记录，和认改动的留底（没动、问他的也在里面）。
    本来就要删的那几轮不算。返回 {(对话, 第几轮)}。"""
    reminders = [i[2] for i in ids if i[:2] == (CHAT_SOURCE, REMINDER)]
    if not reminders:
        return set()
    rows = cur.execute(
        "SELECT payload->'where'->>'conversation_id' AS c, (payload->'where'->>'turn')::int AS n FROM records"
        " WHERE erased_by IS NULL AND source_id = %s AND kind = %s AND payload->'where'->>'by' = 'chat'"
        " AND payload->>'reminder_id' = ANY(%s) UNION SELECT split_part(ext_id, '/', 1), split_part(ext_id, '/', 2)::int"
        " FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = %s AND payload->'reminder_ids' ?| %s",
        (CHAT_SOURCE, CORRECTION, reminders, CHAT_SOURCE, AUDIT_CORRECT, reminders)).fetchall()
    return {(r["c"], r["n"]) for r in rows if (CHAT_SOURCE, AUDIT_CORRECT, f"{r['c']}/{r['n']}") not in ids}


def _from_turns(cur: Cursor, ids: set, used: set[tuple[str, int]]) -> tuple[dict[str, int], set]:
    """带 --turns 时从用到了的那几轮（used）起删什么：（每个对话从第几轮起，按身份删的）。那几轮里建的提醒又在别的对话里改过的，
    那边从改它的那一轮起也算，一直找到没有新的。ids：本来就要删的。"""
    first: dict[str, int] = {}
    doomed: set = set()
    while (new := {c: min(n for x, n in used if x == c) for c, _ in used}) != first:
        first = new
        doomed = set().union(*(_turns_from(cur, c, n) for c, n in first.items()))
        used = used | _touched(cur, ids | doomed)
    return first, doomed


def _heads(cur: Cursor, where: str, args: list) -> list[dict]:
    return cur.execute(f"SELECT DISTINCT ON (r.source_id, r.kind, r.ext_id) r.* FROM records r WHERE r.erased_by IS NULL AND {where}"
                       " ORDER BY r.source_id, r.kind, r.ext_id, r.t_captured DESC, r.seq DESC", args).fetchall()


def _scrub(cur: Cursor, ids: set) -> list[tuple[str, dict]]:
    """改过、问过被删的提醒、自己留着的那几轮（_touched）：本机写的字里来自这些提醒的擦掉，每条记录写一个擦掉以后的新版本，
    旧版本清空。返回 [(写它的设备, 新版本)]。
      · 秘书网关的那一轮，和同一个对话后面的几轮（发出去的历史里抄着它）：gateway.scrub；
      · 认改动的留底：只留编号（改了哪几条、哪几条提醒）；
      · 这一轮发不发云端的那条决定：认出的是什么事不留。"""
    from . import sensitive
    from .gateway import scrub           # 秘书网关也用这个文件
    out: list[tuple[str, dict]] = []

    def again(h: dict, payload: dict) -> None:
        if payload != h["payload"]:
            out.append((h["device_id"], {
                "source": h["source_id"], "kind": h["kind"], "ext_id": h["ext_id"], "t_event_ms": _ms(h["t_event"]),
                "t_captured_ms": _ms(h["t_captured"]), "tz_offset_min": h["tz_offset_min"], "payload": payload}))
    touched = _touched(cur, ids)
    texts = {r["t"] for r in cur.execute(
        "SELECT DISTINCT payload->>'text' AS t FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = %s AND ext_id = ANY(%s)",
        (CHAT_SOURCE, REMINDER, [i[2] for i in ids if i[:2] == (CHAT_SOURCE, REMINDER)]))} if touched else set()
    for conv in sorted({c for c, _ in touched}):
        ns = {n for c, n in touched if c == conv}
        turns = sorted((h for h in _heads(cur, f"r.source_id = %s AND r.kind = %s AND split_part(r.ext_id, '/', 1) = %s AND {_TURN_NO} >= %s",
                                          [GW_SOURCE, TURN, conv, min(ns)]) if (GW_SOURCE, TURN, h["ext_id"]) not in ids),
                       key=lambda h: h["payload"]["turn"])
        clean = scrub([h["payload"] for h in turns], ns, texts)
        for h, q in zip(turns, clean):
            again(h, q)
        for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.ext_id = ANY(%s)",
                        [CHAT_SOURCE, AUDIT_CORRECT, [f"{conv}/{n}" for n in ns]]):
            again(h, {**h["payload"], "found": [], "made": [{"id": m["id"]} for m in h["payload"]["made"]], "unclear": [], "local_note": None,
                      "erased": True})
        seen = {h["payload"]["turn"]: [sensitive.seen(p["sensitive"], h["payload"]["codes"]) for p in (h["payload"], q)]
                for h, q in zip(turns, clean) if q.get("sensitive")}
        for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.payload->>'point' = 'cloud' AND r.payload->>'conversation_id' = %s"
                             " AND (r.payload->>'turn')::int = ANY(%s)", [CHAT_SOURCE, DECISION, conv, list(seen)]):
            again(h, {**h["payload"], "why": h["payload"]["why"].replace(*seen[h["payload"]["turn"]])})
    return out


def scrubbed(conn: Connection | Cursor, conversation: str, turn: str, since: int) -> bool:
    """写一轮问答之前，调用方拿着收件的锁查：since 以后有没有哪次删除擦过这个对话里到这一轮为止的哪一轮（_scrub）：
    正在跑的这一轮带着擦以前的历史、代号，不能再写。"""
    return conn.execute(
        "SELECT 1 FROM records r, jsonb_array_elements_text(r.payload->'scrubbed') x WHERE r.source_id = %s AND r.kind = %s AND r.seq > %s"
        " AND split_part(x, '/', 1) = %s AND split_part(x, '/', 2)::int <= %s LIMIT 1",
        (SOURCE, ERASE, since, conversation, int(turn))).fetchone() is not None


def _memory_from(cur: Cursor, conversation: str, first: int) -> list[dict]:
    """记住的事里从这个对话（第 first 轮起）来的版本：这一句是在那里说的（origin），或这一版是那里的一句话引起的（cause：
    建的、换掉别的、撤销）。按行删、不进拒收名单：你后来亲手改的版本是你自己写的，留着；删完它回到剩下的最后一版。"""
    return _rows_where(cur, "JOIN (SELECT seq FROM records WHERE source_id = %s AND kind = ANY(%s) AND erased_by IS NULL AND ("
                            " (payload->'origin'->>'conversation_id' = %s AND (payload->'origin'->>'turn')::int >= %s)"
                            " OR (payload->'cause'->>'conversation_id' = %s AND (payload->'cause'->>'turn')::int >= %s))) m"
                            " ON r.seq = m.seq", [CHAT_SOURCE, [FACT, HABIT], conversation, first, conversation, first])


def _errand_all(cur: Cursor, ids: list[str]) -> tuple[set, list[dict]]:
    """这几件办的事（整件）：（按身份删的：errand.* 的所有记录、由它们写出来的决定和更正、摘要记住的事的留底；
    按行删的：从他办事时说的话里记住的事——和对话里说的一个规矩，见 _memory_from）。"""
    found = _ids(cur.execute(
        "SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND ("
        " (source_id = %s AND split_part(ext_id, '/', 1) = ANY(%s))"
        " OR (source_id = 'secretary' AND payload->'errand'->>'id' = ANY(%s))"
        " OR (source_id = %s AND kind = %s AND split_part(ext_id, '/', 1) = ANY(%s)))",
        (errand.SOURCE, ids, ids, CHAT_SOURCE, AUDIT_REMEMBER, ids)))
    return found, _rows_where(cur, "JOIN (SELECT seq FROM records WHERE source_id = %s AND kind = ANY(%s) AND erased_by IS NULL AND"
                                   " (payload->'origin'->'errand'->>'id' = ANY(%s) OR payload->'cause'->'errand'->>'id' = ANY(%s))) m"
                                   " ON r.seq = m.seq", [CHAT_SOURCE, [FACT, HABIT], ids, ids])


def _memory_entry(cur: Cursor, mid: str) -> tuple[set, list[dict]]:
    """彻底删一条记住的事：（按身份删的：这一条的所有版本、记下它的决定记录和更正记录；按行删的：它引起的别的条目的版本——
    换掉别的那条、撤销它时让别的那条回来的那一版：删完别的那条回到以前的样子）。"""
    kind = FACT if mid.startswith("f") else HABIT
    ids = {(CHAT_SOURCE, kind, mid)} | _ids(cur.execute(
        "SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = ANY(%s)"
        " AND payload->>'memory_id' = %s", (CHAT_SOURCE, [DECISION, CORRECTION], mid)))
    return ids, _rows_where(cur, "JOIN (SELECT seq FROM records WHERE source_id = %s AND kind = ANY(%s) AND erased_by IS NULL"
                                 " AND payload->'cause'->>'entry' = %s AND ext_id <> %s) m ON r.seq = m.seq",
                            [CHAT_SOURCE, [FACT, HABIT], mid, mid])


def _merge(*parts: list[dict]) -> list[dict]:
    return sorted({r["seq"]: r for part in parts for r in part}.values(), key=lambda r: r["seq"])


def _memo_derived(cur: Cursor, seqs: list[int]) -> set:
    """从这几版口述备忘筛出来的（secretary/memos.py，payload 里 memo.seq 是那一版）：提醒、“记下了什么”那条主动消息、
    筛的留底、决定记录，这些提醒的跟进留底、到点发的消息、决定记录，这些消息的推送记录。"""
    ids = _ids(cur.execute(
        "SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = ANY(%s)"
        " AND payload->'memo'->>'seq' = ANY(%s)",
        (CHAT_SOURCE, [REMINDER, PROACTIVE, AUDIT_MEMO, DECISION, CORRECTION], [str(s) for s in seqs])))
    reminders = [i[2] for i in ids if i[1] == REMINDER]
    ids |= _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = ANY(%s) AND payload->>'reminder_id' = ANY(%s)",
                            (CHAT_SOURCE, [AUDIT_FOLLOWUP, PROACTIVE, DECISION, CORRECTION], reminders)))
    return ids | _pushes(cur, [i[2] for i in ids if i[1] == PROACTIVE])


def _followers(cur: Cursor, ids: set) -> set:
    """跟着删的（按身份）：挂在要删的决定上的更正记录；要删的更正记录、记忆引出的“以后都这样吗”（chat.learn、看它的
    留底 audit.learn、问的那条主动消息和推送）。从它学来的习惯不跟着删（是你答了“是”记下的，要删用 erase memory）。
    问一个名字是不是隐私的（names.py，也是 chat.learn）：自己要删的、判断它的那条决定要删的，连同问的消息、你答了以后写的决定。
    要删的提醒、更正是在没答完的一轮里建的、改的：那一轮说办了什么的那条主动消息（made，secretary/again.py）。"""
    picked = lambda kind: [i[2] for i in ids if i[0] == CHAT_SOURCE and i[1] == kind]   # noqa: E731
    out = _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                           " AND kind = %s AND payload->>'decision_id' = ANY(%s)", (CHAT_SOURCE, CORRECTION, picked(DECISION))))
    fixes = picked(CORRECTION) + [i[2] for i in out]
    learns = cur.execute("SELECT DISTINCT ext_id, payload->>'message_id' AS m FROM records WHERE erased_by IS NULL"
                         " AND source_id = %s AND kind = %s AND (payload->>'correction_id' = ANY(%s) OR payload->>'habit_id' = ANY(%s)"
                         " OR ext_id = ANY(%s) OR payload->>'decision_id' = ANY(%s))",
                         (CHAT_SOURCE, LEARN, fixes, picked(FACT) + picked(HABIT), picked(LEARN), picked(DECISION))).fetchall()
    said = [r["m"] for r in learns if r["m"]]
    out |= _ids(cur.execute(
        "SELECT DISTINCT m.source_id, m.kind, m.ext_id FROM records m JOIN records x ON x.source_id = m.source_id AND x.erased_by IS NULL"
        " AND (x.kind = %s AND x.ext_id = ANY(%s) AND x.payload->>'conversation_id' = m.payload->>'conversation_id'"
        "      AND x.payload->'turn' = m.payload->'turn'"
        "   OR x.kind = %s AND x.ext_id = ANY(%s) AND x.payload->'where'->>'conversation_id' = m.payload->>'conversation_id'"
        "      AND x.payload->'where'->'turn' = m.payload->'turn')"
        " WHERE m.erased_by IS NULL AND m.source_id = %s AND m.kind = %s AND m.payload->>'reason' = 'made'",
        (REMINDER, picked(REMINDER), CORRECTION, fixes, CHAT_SOURCE, PROACTIVE)))
    out |= _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = %s AND payload->'detail'->>'learn_id' = ANY(%s)",
                            (CHAT_SOURCE, DECISION, [r["ext_id"] for r in learns])))
    return (out | _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL"
                                   " AND source_id = %s AND kind = %s AND ext_id = ANY(%s)", (CHAT_SOURCE, AUDIT_LEARN, fixes)))
            | {(CHAT_SOURCE, LEARN, r["ext_id"]) for r in learns} | {(CHAT_SOURCE, PROACTIVE, m) for m in said}
            | _pushes(cur, said))


def _said(cur: Cursor, mid: str) -> list[dict]:
    """这条记住的事是在哪几个对话、哪一轮（办哪件事时）说的（各版本的来源），先说的在前。"""
    return [{"errand": r["e"]} if r["e"] else {"conversation_id": r["c"], "turn": int(r["t"])} for r in cur.execute(
        "SELECT DISTINCT payload->'origin'->>'conversation_id' AS c, payload->'origin'->>'turn' AS t,"
        " payload->'origin'->'errand'->>'id' AS e FROM records"
        " WHERE erased_by IS NULL AND source_id = %s AND kind = %s AND ext_id = %s AND payload->'origin'->>'by' = 'said'"
        " ORDER BY 1, 2, 3", (CHAT_SOURCE, FACT if mid.startswith("f") else HABIT, mid))]


def _check_ids(cur: Cursor, checks: list[str]) -> set:
    """看清单的这几次：留底、它发出的主动消息和那条决定记录、推送记录。"""
    ids = {(CHAT_SOURCE, AUDIT_CHECK, c) for c in checks}
    said = [r["m"] for r in cur.execute("SELECT DISTINCT payload->>'message_id' AS m FROM records WHERE source_id = %s"
                                        " AND kind = %s AND ext_id = ANY(%s) AND payload->>'message_id' IS NOT NULL",
                                        (CHAT_SOURCE, AUDIT_CHECK, checks))]
    told = _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = %s AND payload->>'message_id' = ANY(%s)", (CHAT_SOURCE, DECISION, said)))
    return ids | told | {(CHAT_SOURCE, PROACTIVE, m) for m in said} | _pushes(cur, said)


def _references(cur: Cursor, erased: list[dict]) -> tuple[list[tuple[str, int]], list[str]]:
    """引用过被删内容的（erased：被删的行，带 seq、source_id、kind、t_event）：秘书网关的每一轮、看清单的每一次
    （当前版本的 found；判据见 _hit）。返回（[(对话, 第几轮)], [看清单的 ext_id]）。"""
    rows = cur.execute(
        "SELECT r.source_id, r.kind, r.ext_id, r.payload->'found' AS found FROM records r WHERE r.erased_by IS NULL"
        " AND ((r.source_id = %s AND r.kind = %s) OR (r.source_id = %s AND r.kind = %s)) AND r.payload ? 'found'"
        " AND jsonb_typeof(r.payload->'found') = 'array' AND NOT EXISTS (SELECT 1 FROM records n"
        " WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id AND n.erased_by IS NULL"
        " AND (n.t_captured, n.seq) > (r.t_captured, r.seq))", (GW_SOURCE, TURN, CHAT_SOURCE, AUDIT_CHECK)).fetchall()
    found = [e for r in rows for e in r["found"]]
    if not found or not erased:
        return [], []
    hit = _hit(cur, found, erased, _starts(cur, erased))
    hits = [r for r in rows if any(hit(e) for e in r["found"])]
    return ([(r["ext_id"].rsplit("/", 1)[0], int(r["ext_id"].rsplit("/", 1)[1])) for r in hits if r["kind"] == TURN],
            [r["ext_id"] for r in hits if r["kind"] == AUDIT_CHECK])


def _names_from(cur: Cursor, erased: list[dict]) -> set:
    """判断一个名字是不是隐私时看过被删内容的决定记录（secretary/names.py，detail.found；判据见 _hit）：里面有照原文写的理由。"""
    rows = cur.execute("SELECT ext_id, payload->'detail'->'found' AS found FROM records WHERE erased_by IS NULL AND source_id = %s"
                       " AND kind = %s AND payload->>'point' = 'name' AND jsonb_array_length(payload->'detail'->'found') > 0",
                       (CHAT_SOURCE, DECISION)).fetchall()
    if not rows or not erased:
        return set()
    hit = _hit(cur, [e for r in rows for e in r["found"]], erased, _starts(cur, erased))
    return {(CHAT_SOURCE, DECISION, r["ext_id"]) for r in rows if any(hit(e) for e in r["found"])}


def _starts(cur: Cursor, erased: list[dict]) -> set[int]:
    """含被删帧的那几个片段的第一帧（片段表还没重切）。"""
    return {r["first"] for r in cur.execute("SELECT frame_seqs[1] AS first FROM screen_segments WHERE frame_seqs && %s::bigint[]",
                                            ([r["seq"] for r in erased if r["kind"] == FRAME],))}


def _hit(cur: Connection | Cursor, found: list[dict], erased: list[dict], starts: set[int]) -> Callable[[dict], bool]:
    """引用判据（删除时找引用过的问答 _references、判断过的名字 _names_from、写问答和看清单之前查 touches_erased，共用这一份）：
    found 里的一项（{kind, seq, t}）用到了被删的内容——
      · 用到的记录被删了；
      · 用到的屏幕片段、看图描述是含被删帧的那几段之一（starts：这几段的第一帧，按删除时重切以前的片段表）；
      · 用到的那一小时、那一天的总结里有被删的帧或口述备忘。"""
    seqs = {r["seq"] for r in erased}
    times = sorted(r["t_event"] for r in erased if r["kind"] in (FRAME, VOICE_MEMO))
    ends = {(s["level"], s["t_start"]): s["t_end"] for s in cur.execute(
        "SELECT level, t_start, t_end FROM screen_summaries WHERE t_start = ANY(%s)",
        ([datetime.fromisoformat(e["t"]) for e in found if e["kind"] in SUMMARY_SPAN],))}

    def hit(e: dict) -> bool:
        if e["seq"] in seqs:
            return True
        if e["kind"] in SEGMENT_KINDS:
            return e["seq"] in starts
        if e["kind"] in SUMMARY_SPAN:
            level, span = SUMMARY_SPAN[e["kind"]]
            start = datetime.fromisoformat(e["t"])
            i = bisect_left(times, start)
            return i < len(times) and times[i] < ends.get((level, start), start + span)
        return False

    return hit


def ledger_top(conn: Connection | Cursor) -> int:
    """总账现在最大的编号。问答、看清单开始查资料以前记下它：之后的删除记录编号都比它大（写总账都拿收件的锁）。"""
    return conn.execute("SELECT coalesce(max(seq), 0) AS n FROM records").fetchone()["n"]


def touches_erased(conn: Connection | Cursor, found: list[dict] | None, since: int, *, always: bool = False) -> bool:
    """写一轮问答、一次看清单的留底（或它要发的消息）之前，调用方拿着收件的锁查：它用到的资料（found）有没有被 since 以后
    带 --turns 的删除删掉（判据 _hit，和删除时找引用过的问答一样）。删除那一刻这一轮还没写进总账，删除命令找不到它，
    只能写的时候自己认。不带 --turns 的删除不算（不加不动：正在跑的照写）；always：
    不管带不带都算（判断名字的决定记录，删原文时总是跟着删）。"""
    if not found:
        return False
    erases = conn.execute("SELECT seq, payload->'segment_starts' AS starts FROM records WHERE source_id = %s AND kind = %s"
                          " AND seq > %s AND (%s OR (payload->'scope'->>'turns')::boolean)", (SOURCE, ERASE, since, always)).fetchall()
    if not erases:
        return False
    erased = conn.execute("SELECT seq, source_id, kind, t_event FROM records WHERE erased_by = ANY(%s)",
                          ([e["seq"] for e in erases],)).fetchall()
    hit = _hit(conn, found, erased, {x for e in erases for x in e["starts"] or []})
    return any(hit(e) for e in found)


def _rows(cur: Cursor, ids: set) -> list[dict]:
    """这些记录的所有版本（还没删的）。"""
    if not ids:
        return []
    s, k, x = (list(v) for v in zip(*ids))
    return _rows_where(cur, "JOIN unnest(%s::text[], %s::text[], %s::text[]) e(s, k, x)"
                            " ON r.source_id = e.s AND r.kind = e.k AND r.ext_id = e.x", [s, k, x])


def _rows_where(cur: Cursor, join: str, args: list) -> list[dict]:
    return cur.execute(
        "SELECT r.seq, r.source_id, r.kind, r.ext_id, r.t_event, r.t_received, r.batch_sha256,"
        " octet_length(r.payload::text) AS size, CASE WHEN r.kind = %s THEN r.payload END AS message"
        f" FROM records r {join} WHERE r.erased_by IS NULL ORDER BY r.seq", [MESSAGE, *args]).fetchall()


def _rule_frames(cur: Cursor, s: Scope) -> dict:
    """只删图的规则挑出的帧：那个 App 的、过了天数的、图还在的（还在某个 MP4 段里没换黑，或者自带着图）。"""
    out = {}
    for rule in s.rules or []:
        args = (FRAME, rule.app, s.now - timedelta(days=rule.days))
        for r in cur.execute(
                "SELECT r.source_id, r.ext_id, r.t_event FROM screen_frame_video v JOIN records r ON r.source_id = v.source_id"
                " AND r.kind = %s AND r.ext_id = v.frame_ext_id WHERE r.erased_by IS NULL AND r.payload->>'app' = %s"
                " AND r.t_event < %s UNION SELECT r.source_id, r.ext_id, r.t_event FROM record_blobs b JOIN records r"
                " ON r.seq = b.record_seq WHERE r.kind = %s AND r.erased_by IS NULL AND r.payload->>'app' = %s AND r.t_event < %s",
                args + args):
            out[(r["source_id"], r["ext_id"])] = r["t_event"]
    return out


def _videos(cur: Cursor, frames: dict) -> list[Video]:
    """这些帧在哪些 MP4 段里（按总账里段的当前版本，不等投影器）。"""
    out = []
    for source in {f[0] for f in frames}:
        times = [t for (src, _), t in frames.items() if src == source]
        for h in cur.execute(
                "SELECT DISTINCT ON (r.ext_id) r.* FROM records r WHERE r.source_id = %s AND r.kind = %s"
                " AND r.erased_by IS NULL AND r.t_event <= %s AND coalesce(r.t_event_end, r.t_event) >= %s"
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
                                                  " AND ext_id = %s AND erased_by IS NULL", (source, VIDEO, h["ext_id"]))]
            out.append(Video(h, seqs, b["sha256"], b["mime"], b["name"],
                             {f["offset_index"] for f in new if f["ext_id"] in hit}, new, all(f.get("erased") for f in new)))
    return out


def _reindex(cur: Cursor, rows: list[dict], ids: set) -> list[int]:
    """被删的消息里，同一句话（App、对话、谁、说了什么一样）还有没删的：每句挑最早的一条，投影器换它进检索。"""
    said = {(r["source_id"], message_key(r["message"])) for r in rows if r["message"] and r["message"].get("body")}
    if not said:
        return []
    best: dict[tuple, int] = {}
    erased = {x["seq"] for x in rows}
    for r in cur.execute(
            "SELECT r.seq, r.source_id, r.kind, r.ext_id, r.payload FROM records r WHERE r.kind = %s"
            " AND r.payload->>'body' = ANY(%s) AND NOT r.gone AND r.erased_by IS NULL AND NOT EXISTS (SELECT 1 FROM records n"
            " WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id AND n.erased_by IS NULL"
            " AND (n.t_captured, n.seq) > (r.t_captured, r.seq))",
            (MESSAGE, list({r["message"]["body"] for r in rows if r["message"] and r["message"].get("body")}))):
        k = (r["source_id"], message_key(r["payload"]))
        if k in said and r["seq"] not in erased and r["seq"] < best.get(k, r["seq"] + 1):
            best[k] = r["seq"]
    return sorted(best.values())


def _screenpipe(s: Scope) -> dict:
    if s.seq is not None:
        return {"action": None, "note": "收件时补删，不动 Screenpipe"}
    if s.rules is not None:
        return {"action": None, "note": "Screenpipe 只能按时间段删，不能按 App：那边的图最多还留 7 天"}
    if s.conversation is not None or s.memory is not None:
        return {"action": None, "note": "秘书的对话、记住的事不在 Screenpipe 里"}
    if s.errand is not None:
        return {"action": None, "note": "没动。办事时浏览器开着的画面在屏幕记录里，要删用 erase range"}
    if s.app is not None or s.chat:
        return {"action": None, "note": "Screenpipe 只能按时间段删，不能按 App、对话：那边最多还留 7 天"
                                        "（这期间它再送来的，这边照样补删）"}
    if s.source not in (None, SCREEN):
        return {"action": None, "note": "不是屏幕记录"}
    # local_only：连同本机的 MP4、截图文件一起删（不加只删库里的行，文件成了以后谁都不清的孤儿）。
    # 它按 BETWEEN 删（两头都算）：结束减 1 毫秒，和这边的前闭后开一样
    return {"action": "delete-range", "start": s.t_from.astimezone(timezone.utc).isoformat(),
            "end": (s.end - timedelta(milliseconds=1)).astimezone(timezone.utc).isoformat()}


def plan(conn: Connection, s: Scope, store: BlobStore | None = None) -> Plan:
    """算出会删什么。只读。store：s.since 有值时数 MP4 段的帧用（_late）。"""
    cur = conn.cursor()
    p = Plan(s, screenpipe=_screenpipe(s))
    if s.rules is not None:
        return _images(cur, p)
    if s.memory is not None:
        p.identity, caused = _memory_entry(cur, s.memory)
        p.rows = _merge(_rows(cur, p.identity), caused)
        p.said = _said(cur, s.memory)
    elif s.conversation is not None:
        p.identity = _secretary_conversation(cur, s.conversation)
        p.rows = _merge(_rows(cur, p.identity), _memory_from(cur, s.conversation, 1))
    elif s.errand is None:
        seqs, p.links = _window(cur, s)
        p.rows = _rows_where(cur, "JOIN unnest(%s::bigint[]) w(seq) ON r.seq = w.seq", [list(seqs)])
    p.errands = [s.errand] if s.errand else sorted({errand.id_of(r["ext_id"]) for r in p.rows if r["source_id"] == errand.SOURCE})
    if p.errands:                # 整件一起删：不用 --turns
        ids, told = _errand_all(cur, p.errands)
        p.identity = p.identity | ids
        p.rows = _merge(p.rows, _rows(cur, ids), told)
    p.frames = {(r["source_id"], r["ext_id"]): r["t_event"] for r in p.rows if r["kind"] == FRAME}
    memos = [r["seq"] for r in p.rows if r["kind"] == VOICE_MEMO]
    if memos:                    # 从删掉的备忘筛出来的东西一起删（按身份，所有版本）：不用 --turns
        ids = _memo_derived(cur, memos)
        p.identity = p.identity | ids
        p.rows = _merge(p.rows, _rows(cur, ids))
    if s.seq is None and (s.windowed or s.errand):
        turns, checks = _references(cur, p.rows)
        used = set(turns) | _touched(cur, p.identity)
        first, ids = _from_turns(cur, p.identity, used)
        gone = {i[2] for i in ids if i[:2] == (GW_SOURCE, TURN)}
        p.turns = {"referencing": len(used), "later": len(gone - {f"{c}/{n}" for c, n in used}), "checks": len(checks)}
        if s.turns and (used or checks):
            ids = ids | _check_ids(cur, checks)
            p.identity = p.identity | ids
            p.rows = _merge(p.rows, _rows(cur, ids), *(_memory_from(cur, c, n) for c, n in first.items()))
    if s.seq is None and (names := _names_from(cur, p.rows) - p.identity):    # 看着这些原文判断过的名字：不用 --turns
        p.identity = p.identity | names
        p.rows = _merge(p.rows, _rows(cur, names))
    if more := _followers(cur, p.identity) - p.identity:
        p.identity = p.identity | more
        p.rows = _merge(p.rows, _rows(cur, more))
    if s.conversation is not None:
        p.learned = _learned(cur, [i[2] for i in p.identity if i[0] == CHAT_SOURCE and i[1] == CORRECTION])
    p.scrub = _scrub(cur, p.identity)
    p.rows = _merge(p.rows, _rows(cur, p.scrubbed))
    return _finish_plan(cur, p, store=store)


def _learned(cur: Cursor, fixes: list[str]) -> list[str]:
    """从这些改动学来的习惯（你答“以后都这样吗”记下的）：不跟着删，预演里列出编号。"""
    return sorted({r["ext_id"] for r in cur.execute(
        "SELECT DISTINCT ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = %s"
        " AND payload->'origin'->>'correction_id' = ANY(%s)", (CHAT_SOURCE, HABIT, fixes))}, key=lambda m: int(m[1:]))


def _images(cur: Cursor, p: Plan) -> Plan:
    p.frames = _rule_frames(cur, p.scope)
    p.videos = _videos(cur, p.frames)
    whole = {(v.head["source_id"], VIDEO, v.head["ext_id"]) for v in p.videos if v.whole}
    p.rows = _rows(cur, whole)
    attached = cur.execute(
        "SELECT r.seq, r.source_id, r.ext_id, EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq = r.seq) AS has"
        " FROM records r WHERE r.kind = %s AND r.erased_by IS NULL AND (r.source_id, r.ext_id) IN"
        " (SELECT * FROM unnest(%s::text[], %s::text[]))",
        (FRAME, [f[0] for f in p.frames], [f[1] for f in p.frames])).fetchall()
    p.attached = sum(r["has"] for r in attached)
    done = ({(r["source_id"], r["ext_id"]) for r in attached if r["has"]}
            | {(v.head["source_id"], f["ext_id"]) for v in p.videos for f in v.frames if f["offset_index"] in v.black})
    p.frames = {k: t for k, t in p.frames.items() if k in done}
    p.image_rows = [r["seq"] for r in attached if (r["source_id"], r["ext_id"]) in done]
    return _finish_plan(cur, p, videos=False)


def _late(cur: Cursor, store: BlobStore, p: Plan) -> None:
    """按时间段删、Screenpipe 那边也删了的：调 delete-range 以后、拿到锁以前收进来的 MP4 段（收的时候这个窗还没记下，
    black_incoming 没认出来），文件里有、payload 里没列的帧也换黑。"""
    s = p.scope
    have = {v.head["seq"]: v for v in p.videos}
    for h in cur.execute(
            "SELECT r.* FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.erased_by IS NULL AND NOT r.gone"
            " AND r.t_received >= %s AND r.t_event < %s AND coalesce(r.t_event_end, r.t_event) >= %s AND NOT EXISTS"
            " (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id"
            " AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))",
            (SCREEN, VIDEO, s.since, s.end + MARGIN, s.t_from - MARGIN)).fetchall():
        b = cur.execute("SELECT sha256, mime, name FROM record_blobs WHERE record_seq = %s AND role = 'original'",
                        (h["seq"],)).fetchone()
        unlisted = (set(range(video.count(video.read(cur, store, b["sha256"]))))
                    - {f["offset_index"] for f in h["payload"]["frames"]})
        if not unlisted:
            continue
        if h["seq"] in have:
            have[h["seq"]].black |= unlisted
            continue
        seqs = [r["seq"] for r in cur.execute("SELECT seq FROM records WHERE source_id = %s AND kind = %s"
                                              " AND ext_id = %s AND erased_by IS NULL", (SCREEN, VIDEO, h["ext_id"]))]
        p.videos.append(Video(h, seqs, b["sha256"], b["mime"], b["name"], unlisted, h["payload"]["frames"], False))


def _finish_plan(cur: Cursor, p: Plan, videos: bool = True, store: BlobStore | None = None) -> Plan:
    """文件、批次、受影响的投影、要换进检索的消息。"""
    s = p.scope
    if videos:
        p.videos = _videos(cur, p.frames)
        if s.since is not None:
            _late(cur, store, p)
        whole = {(v.head["source_id"], VIDEO, v.head["ext_id"]) for v in p.videos if v.whole}
        if whole:
            p.rows = sorted({r["seq"]: r for r in p.rows + _rows(cur, whole)}.values(), key=lambda r: r["seq"])
        p.attached = cur.execute("SELECT count(*) AS n FROM record_blobs b JOIN records r ON r.seq = b.record_seq"
                                 " WHERE r.kind = %s AND r.seq = ANY(%s)", (FRAME, [r["seq"] for r in p.rows])
                                 ).fetchone()["n"]
    p.unlink = sorted({r["seq"] for r in p.rows} | set(p.image_rows) | {x for v in p.videos for x in v.seqs})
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
            f"SELECT level, count(*) AS n FROM screen_summaries s WHERE {_AT_BUCKETS} GROUP BY level",
            (_buckets(_in_summaries(p.rows)), BUCKET))}
        p.reindex = _reindex(cur, p.rows, _ids(p.rows))
        p.transcripts = cur.execute("SELECT count(*) AS n FROM voice_transcripts WHERE record_seq = ANY(%s)",
                                    ([r["seq"] for r in p.rows],)).fetchone()["n"]
        p.names = cur.execute("SELECT count(*) AS n FROM name_texts WHERE seqs && %s::bigint[]",
                              ([r["seq"] for r in p.rows],)).fetchone()["n"]
        erased = {r["seq"] for r in p.rows}
        for kind, mid in sorted({(r["kind"], r["ext_id"]) for r in p.rows if r["kind"] in (FACT, HABIT)}):
            live = [r["seq"] for r in cur.execute("SELECT seq FROM records WHERE source_id = %s AND kind = %s AND ext_id = %s"
                                                  " AND erased_by IS NULL", (CHAT_SOURCE, kind, mid))]
            p.memory["gone" if set(live) <= erased else "kept"].append(mid)
    return p


def report(p: Plan) -> dict:
    """会删（删了）多少：预演打出来的、删除记录里写的。不含被删的内容。"""
    heads = {i: i[1] for i in _ids(p.rows) - p.scrubbed}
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
        "turns": {**p.turns, "erased": bool(p.scope.turns and (p.turns["referencing"] or p.turns["checks"]))},
        "scrubbed": sorted(x for _, kind, x in p.scrubbed if kind == TURN),     # 留着、擦掉了几个字的问答：对话/第几轮
        "reindex": p.reindex,
        "transcripts": p.transcripts,
        "names": p.names,
        "memory": {k: len(v) for k, v in p.memory.items()},
        "errands": len(p.errands),
        **({"said": p.said} if p.scope.memory is not None else {}),
        **({"learned": p.learned} if p.scope.conversation is not None else {}),
        "screenpipe": dict(p.screenpipe),
    }


# ───────────── 真删 ─────────────

def _ms(t: datetime) -> int:
    return round(t.timestamp() * 1000)


@dataclass
class Encoded:
    """新编出来的 MP4：临时文件、指纹、大小；从哪个文件（src，文件库的 key）把哪几帧换黑编的，原文件有几帧。"""
    path: str
    sha: str
    size: int
    src: str
    black: list[int]
    frames: int


def _encode(store: BlobStore, src: str, black: set[int], made: list[str]) -> Encoded:
    """文件库里的 src 这个 MP4，把这几帧换成黑帧，新文件先放进文件库的 tmp/（不算进文件库），写完落盘。
    编出来的帧数要和原文件自己的一样（payload 里列的帧可以比文件里少：搬之前 Screenpipe 那边删了几帧的行）。
    数据库提交以后才放进文件库（finish_files，放之前再核对一遍）；没提交的，调用方删掉 made 里的临时文件。"""
    mp4 = store.get_bytes(src)
    frames = video.count(mp4)
    out = video.black_frames(mp4, black)
    if (n := video.count(out)) != frames:
        raise ValueError(f"换黑帧以后的 MP4 有 {n} 帧，原文件有 {frames} 帧")
    fd, path = tempfile.mkstemp(dir=store.tmp_dir(), prefix="erase-", suffix=".mp4")
    made.append(path)
    with os.fdopen(fd, "wb") as f:
        f.write(out)
        f.flush()
        os.fsync(f.fileno())
    dir_fd = os.open(store.tmp_dir(), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    return Encoded(path, sha256_hex(out), len(out), src, sorted(black), frames)


def _later(cur: Cursor, keys: list[str], seq: int | None, after: int | None = None) -> None:
    """提交以后删这些文件（after：等投影器 screen_video 跟过这一条）。
    erase_files 的一行：frames 有值的是要放进文件库的新 MP4；frames 空的是要删的。还没放进去的新 MP4 又要删
    （这一段又删了几帧，或者整段删了）：这一行改成要删，tmp、from_key 留着：删的时候连临时文件一起删；
    删以前（投影器跟上以前）读图还认得出原文件（video.source），原文件也等它删了才删。"""
    cur.executemany("INSERT INTO erase_files (key, erase_seq, after_seq) VALUES (%s, %s, %s) ON CONFLICT (key)"
                    " DO UPDATE SET erase_seq = EXCLUDED.erase_seq, after_seq = EXCLUDED.after_seq, frames = NULL,"
                    " done_at = NULL", [(k, seq, after) for k in keys])


def _source(cur: Cursor, store: BlobStore, sha: str) -> tuple[str, set[int]]:
    """在收件的锁里：这一段当前版本的文件从哪儿编（video.source：新 MP4 还在 tmp/ 等着放进去时，是编它的原文件，
    再加上新文件里换黑了的帧）。拿着那个文件在 erase_files 里那一行的锁到提交：后台活删它也要先拿这一行的锁，
    删不到一半；等到锁时它已经删了（新的正好放了进去），再认一次。"""
    for _ in range(2):
        src, black = video.source(cur, store, sha)
        cur.execute("SELECT 1 FROM erase_files WHERE key = %s FOR UPDATE", (src,))
        if store.has(src):
            return src, set(black)
    raise FileNotFoundError(f"MP4 段的文件不在文件库里：{blob_key(sha)}")


def _register(cur: Cursor, e: Encoded, mime: str | None) -> None:
    """新编出来的 MP4 登记进文件表（引用它的记录写进去以前）。"""
    cur.execute("INSERT INTO blobs (sha256, byte_size, mime) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (e.sha, e.size, mime or "video/mp4"))


def _put_later(cur: Cursor, e: Encoded, seq: int | None) -> str:
    """新编出来的 MP4 提交以后从 tmp/ 放进文件库。返回它的 key。"""
    key = blob_key(e.sha)
    cur.execute("INSERT INTO erase_files (key, erase_seq, tmp, from_key, black, frames) VALUES (%s, %s, %s, %s, %s, %s)",
                (key, seq, e.path, e.src, e.black, e.frames))
    return key


def _version(h: dict, frames: list[dict], sha: str, mime: str | None, name: str | None, now: int) -> dict:
    """MP4 段的新版本（同一个 ext_id）：指向新文件。"""
    return {"source": h["source_id"], "kind": VIDEO, "ext_id": h["ext_id"], "t_event_ms": _ms(h["t_event"]),
            "t_event_end_ms": h["t_event_end"] and _ms(h["t_event_end"]), "tz_offset_min": h["tz_offset_min"],
            "t_captured_ms": max(now, _ms(h["t_captured"]) + 1), "payload": {**h["payload"], "frames": frames},
            "blobs": [{"sha256": sha, "role": "original", "mime": mime, "name": name}]}


def _write(conn: Connection, store: BlobStore, p: Plan, rep: dict, encoded: dict, by: str, max_bytes: int,
           made: list[str]) -> tuple[int, list[str], set[str]]:
    """一个事务里（调用方拿着 LEDGER_LOCK）：MP4 段的新版本和删除记录写进总账，清空被删的行，去掉文件引用，
    记下要放进、要删的文件、要改写的批次、拒收名单、窗。返回（删除记录的编号，erase_files 里这次的 key，
    记进去等着放进文件库的临时文件）。"""
    cur = conn.cursor()
    now = _ms(datetime.now(timezone.utc))
    lines, publish = [], []
    for v in p.videos:
        if v.whole:
            continue
        src, extra = _source(cur, store, v.sha)
        e = encoded.get(v.key)
        if e is None or e.src != src or set(e.black) != v.black | extra:   # 拿锁以前编的对不上：在锁里重编
            e = _encode(store, src, v.black | extra, made)
        _register(cur, e, v.mime)
        publish.append(e)
        lines.append(_version(v.head, v.frames, e.sha, v.mime, v.name, now))
    tz = int(datetime.now().astimezone().utcoffset().total_seconds() // 60)
    lines.append({"source": SOURCE, "kind": ERASE, "ext_id": f"{now}-{secrets.token_hex(4)}", "t_event_ms": now,
                  "t_captured_ms": now, "tz_offset_min": tz,
                  # segment_starts：重切以前含被删帧的片段的第一帧（touches_erased 认片段用；片段这时已经重切了）
                  "payload": {"by": by, **rep, "segment_starts": p.segments}})
    for device in sorted({d for d, _ in p.scrub}):
        ingest.append_records(conn, store, device, [x for d, x in p.scrub if d == device], max_bytes)
    seq = ingest.append_records(conn, store, DEVICE, lines, max_bytes)[-1]

    erased = [r["seq"] for r in p.rows]
    cur.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:' || seq, erased_by = %s"
                " WHERE seq = ANY(%s)", (seq, erased))
    cur.execute("UPDATE records SET image_erased_by = %s WHERE seq = ANY(%s)", (seq, p.image_rows))
    cur.execute("DELETE FROM record_blobs WHERE record_seq = ANY(%s)", (p.unlink,))
    files = [f["sha256"] for f in p.files]
    cur.execute("DELETE FROM blobs WHERE sha256 = ANY(%s)", (files,))
    cur.executemany("INSERT INTO erased_blobs (sha256, erase_seq) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    [(f, seq) for f in files])
    # 换下来的旧 MP4：等投影器 screen_video 跟过这一条、新的确实放进了文件库再删
    replaced = {v.sha for v in p.videos if not v.whole}
    _later(cur, [blob_key(f) for f in files if f not in replaced], seq)
    _later(cur, [blob_key(f) for f in files if f in replaced], seq, after=seq)
    _later(cur, [b["object_key"] for b in p.batches], seq)
    new = [_put_later(cur, e, seq) for e in publish]
    cur.executemany("INSERT INTO tombstones (source_id, kind, ext_id, erase_seq) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT DO NOTHING", [(*i, seq) for i in p.identity])
    # 出错记录里可能抄着被删的字（比如模型答坏了的原话）
    cur.execute("DELETE FROM projection_errors WHERE record_seq = ANY(%s)", (erased + p.segments,))
    # 当场删，不等投影器：删除一返回，取记录、检索、总结都不带。投影器之后照常按删完的总账重算、重建。
    #   · 口述备忘的文字（转写表）、筛过的记录（secretary/memos.py）；办的事处理过的记录（secretary/errands.py）；
    #     两样做到一半的（secretary/steps.py：里面有备忘的原话）；
    #   · 扫名字的字（name_scan.forget）：被删记录的那一行，别的记录里都没有的行和列出的名字；
    #   · 检索、向量里被删记录自己的行（备忘自己带来的文字、转写、笔记、消息……）；被删的帧所在的 10 分钟里按 10 分钟算的
    #     那几种（屏幕片段、看图描述、总结、转写：search.BUCKET_DOCS），和检索投影器 flush 删的一样；
    #   · 被删的帧、备忘所在的小时、天的总结（_drop_summaries），连同它们在检索、向量里的行；日记提交以后重写（diary/<天>）；
    #   · 屏幕片段、看图描述两张表（screen_segments、screen_descriptions）：被删的帧所在的 10 分钟当场重切，
    #     对不上新片段的描述删掉——就是这两个投影器自己的 clear、flush，之后它们再做一遍结果一样；
    #     没变的片段、它的描述不动，变了的片段由后台活照留下的帧重新描述。
    cur.execute("DELETE FROM voice_transcripts WHERE record_seq = ANY(%s)", (erased,))
    name_scan.forget(cur, erased)
    cur.execute("DELETE FROM memo_screens WHERE record_seq = ANY(%s)", (erased,))
    cur.execute("DELETE FROM errand_seen WHERE record_seq = ANY(%s)", (erased,))
    cur.execute("DELETE FROM job_steps WHERE record_seq = ANY(%s)", (erased,))
    cur.execute("DELETE FROM search_docs WHERE record_seq = ANY(%s)", (erased,))
    cur.execute("DELETE FROM chunks WHERE record_seq = ANY(%s)", (erased,))
    spans = sorted({(r["source_id"], bucket_of(r["t_event"])) for r in p.rows if r["kind"] == FRAME})
    for table in ("search_docs", "chunks"):
        cur.execute(f"DELETE FROM {table} d USING unnest(%s::text[], %s::timestamptz[]) b(s, t) WHERE d.source_id = b.s"
                    " AND d.kind = ANY(%s) AND d.t_event >= b.t AND d.t_event < b.t + %s",
                    ([x[0] for x in spans], [x[1] for x in spans], BUCKET_DOCS, BUCKET))
    days = _drop_summaries(cur, p.rows)
    _later(cur, [f"{DIARY}{d}" for d in days], seq)
    shots = [r["seq"] for r in p.rows if r["kind"] == FRAME]
    if shots:
        projs = (ScreenSegmentsProjector(), ScreenDescriptionsProjector())
        # 和这两个投影器排队：它们每一轮先锁自己在 projections 里的那一行；正在改同一个 10 分钟的，等它提交了再切
        cur.execute("SELECT 1 FROM projections WHERE name = ANY(%s) FOR UPDATE", ([x.name for x in projs],))
        for proj in projs:
            proj.clear(cur, {}, shots)
            proj.flush(cur)
    s = p.scope
    if s.windowed and s.seq is None:
        cur.execute("INSERT INTO erase_scopes (erase_seq, runs, t_from, t_to, source, app, title, chat, links)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (seq, [seq], s.t_from, s.end, s.source, s.app, s.title, s.chat, Jsonb(p.links)))
    elif s.windowed:
        cur.execute("UPDATE erase_scopes SET runs = array_append(runs, %s), links = %s WHERE erase_seq = %s",
                    (seq, Jsonb(p.links), s.seq))
    keys = [blob_key(f) for f in files] + [b["object_key"] for b in p.batches] + new + [f"{DIARY}{d}" for d in days]
    return seq, keys, {e.path for e in publish}


DIARY = "diary/"     # erase_files 里“提交以后重写这一天的日记文件”：diary/<YYYY-MM-DD>
_AT_BUCKETS = "EXISTS (SELECT 1 FROM unnest(%s::timestamptz[]) b(t) WHERE s.t_start < b.t + %s AND s.t_end > b.t)"


def _in_summaries(rows: list[dict]) -> list[dict]:
    """被删的行里进总结的：屏幕帧、口述备忘。"""
    return [r for r in rows if r["kind"] in (FRAME, VOICE_MEMO)]


def _buckets(rows: list[dict]) -> list[datetime]:
    """这些记录所在的 10 分钟（投影器 screen_summaries 按它找要重算的小时、天）。"""
    return sorted({bucket_of(r["t_event"]) for r in rows})


def _drop_summaries(cur: Cursor, rows: list[dict]) -> list:
    """被删的帧、备忘所在的小时、天的总结删掉，连同它们在检索、向量里的行。删哪些和投影器 screen_summaries 一样：
    碰到这些记录所在的 10 分钟的小时、天（它在资料变了时删、重做；这些记录删了，资料就变了）。
    这一个事务里才收进来的（收件时补删的）从没进过总结，不算。返回日记要重写的那几天。"""
    now = cur.execute("SELECT now() AS t").fetchone()["t"]
    gone = cur.execute(f"DELETE FROM screen_summaries s WHERE {_AT_BUCKETS} RETURNING s.source_id, s.level, s.t_start, s.day",
                       (_buckets([r for r in _in_summaries(rows) if r["t_received"] < now]), BUCKET)).fetchall()
    ids = ([g["source_id"] for g in gone], [summary.HOUR if g["level"] == "hour" else summary.DAY for g in gone],
           [summary.ext_id(g["t_start"]) for g in gone])
    for table in ("search_docs", "chunks"):
        cur.execute(f"DELETE FROM {table} d USING unnest(%s::text[], %s::text[], %s::text[]) g(s, k, x)"
                    " WHERE d.source_id = g.s AND d.kind = g.k AND d.ext_id = g.x", ids)
    return sorted({g["day"] for g in gone})


def execute(pool: ConnectionPool, store: BlobStore, s: Scope, *, by: str, screenpipe: httpx.Client | None,
            max_bytes: int = MAX_BYTES, diary: Path | None = None, memory_files: memory.Files | None = None) -> dict:
    """真删。返回 report()，另加 seq（删除记录的编号；什么都没删是 None）。
    diary：日记文件夹（Settings.diary_dir）：删掉了总结的那几天，提交以后马上重写日记；不给就留给常驻的投影器（一分钟内）。
    memory_files：秘书记住的事的两个文件：删之前读回（你刚改的先记下），删完照剩下的重写；整个过程拿着 MEMORY_LOCK
    （入口这时读回会等着：删到一半读回，会把刚回到以前样子的那一条当成你删掉的）。"""
    with memory.locked(pool) if memory_files else nullcontext() as conn:
        if memory_files:
            memory.pull(memory_files, conn)
        out = _execute(pool, store, s, by=by, screenpipe=screenpipe, max_bytes=max_bytes, diary=diary)
        if memory_files:
            memory.push(memory_files, conn)
    return out


def _execute(pool: ConnectionPool, store: BlobStore, s: Scope, *, by: str, screenpipe: httpx.Client | None,
             max_bytes: int, diary: Path | None) -> dict:
    s.check()
    with pool.connection() as conn:
        p = plan(conn, s)
    sp = p.screenpipe.get("action") == "delete-range"
    if sp and screenpipe is None:   # 在做任何事以前
        raise NotConfigured("按时间段删要连同 Screenpipe 那边一起删：在 .env 里设 SCREENPIPE_TOKEN（搬运器用的那个）")
    if p.empty and not sp and not s.windowed:   # 按时间窗删的没东西也要记下这个窗：删的时候还没搬进来的，以后补删
        return {**report(p), "seq": None}
    result = None
    if sp:
        s = replace(s, since=datetime.now(timezone.utc))
        r = screenpipe.post("/data/delete-range", json={"start": p.screenpipe["start"], "end": p.screenpipe["end"],
                                                        "local_only": True})
        r.raise_for_status()
        result = r.json()
    made: list[str] = []
    try:
        # 重新编码慢（一段约 1 秒）：放在拿锁以前做；拿了锁再算一遍，对不上的那几段在锁里补做
        todo = [v for v in p.videos if not v.whole]
        with pool.connection() as conn:
            srcs = [video.source(conn, store, v.sha) for v in todo]
        encoded = {v.key: _encode(store, src, v.black | set(extra), made) for v, (src, extra) in zip(todo, srcs)}
        with pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            t0 = time.monotonic()
            p = plan(conn, s, store)
            rep = report(p)
            if result is not None:
                rep["screenpipe"]["result"] = result
            seq, keys, used = _write(conn, store, p, rep, encoded, by, max_bytes, made)
            held = time.monotonic() - t0
        made = [m for m in made if m not in used]    # 已经记进 erase_files 的，提交以后放进文件库；别的删掉
    finally:
        for m in made:
            Path(m).unlink(missing_ok=True)
    with pool.connection() as conn:
        finish_files(conn, store, keys, diary)
    log.info("删除记录 %d：%d 条记录、%d 帧的图、%d 个文件；拿着收件的锁 %.1f 秒", seq, len(_ids(p.rows)), len(p.frames),
             len(p.files), held)
    return {**rep, "seq": seq, "locked_s": round(held, 2)}


# ───────────── 收件时 ─────────────

def black_incoming(cur: Cursor, store: BlobStore, recs: list[dict], made: list[str]) -> list[str]:
    """收进来的 MP4 段里有删掉的帧（彻底删了、没有别的版本，或者图删了）：这几帧换成黑帧，记录改成指向新文件、
    这几帧记上 erased；全都是删掉的帧：这条不收（从 recs 里拿掉）。传上来的原文件记进 erased_blobs，收完扫掉（sweep）。
    另外，这一段的时间碰到按时间段删过的窗（Screenpipe 那边也删了的那种）：文件里有、payload 里没列的帧也换黑。
    那是 Screenpipe 压好这一段、搬运器还没搬的时候，delete-range 删掉了它们的行（文件留着），这些帧的画面就是删掉的。
    返回 erase_files 里这次的 key。"""
    videos = [r for r in recs if r["kind"] == VIDEO]
    frames = [(r["source"], f["ext_id"]) for r in videos for f in r["payload"].get("frames", []) if not f.get("erased")]
    if not frames:
        return []
    gone = {(r["s"], r["x"]) for r in cur.execute(
        "SELECT f.s, f.x FROM unnest(%s::text[], %s::text[]) f(s, x) WHERE EXISTS (SELECT 1 FROM records r"
        " WHERE r.source_id = f.s AND r.kind = %s AND r.ext_id = f.x AND (r.erased_by IS NOT NULL OR r.image_erased_by IS NOT NULL))"
        " AND NOT EXISTS (SELECT 1 FROM records r WHERE r.source_id = f.s AND r.kind = %s AND r.ext_id = f.x"
        " AND r.erased_by IS NULL AND r.image_erased_by IS NULL)",
        ([f[0] for f in frames], [f[1] for f in frames], FRAME, FRAME))}
    keys = []
    for r in videos:
        hit = {f["ext_id"]: f["offset_index"] for f in r["payload"]["frames"]
               if not f.get("erased") and (r["source"], f["ext_id"]) in gone}
        old = next(b for b in r["blobs"] if b["role"] == "original")
        black = set(hit.values()) | _unlisted(cur, store, r, old["sha256"])
        if not black:
            continue
        cur.execute("INSERT INTO erased_blobs (sha256) VALUES (%s) ON CONFLICT DO NOTHING", (old["sha256"],))
        r["payload"] = {**r["payload"], "frames": [{**f, "erased": True} if f["ext_id"] in hit else f
                                                   for f in r["payload"]["frames"]]}
        if all(f.get("erased") for f in r["payload"]["frames"]):
            recs.remove(r)
            continue
        e = _encode(store, blob_key(old["sha256"]), black, made)
        _register(cur, e, old["mime"])
        keys.append(_put_later(cur, e, None))
        r["blobs"] = [{**b, "sha256": e.sha} if b is old else b for b in r["blobs"]]
        r["content_sha256"] = ingest._content_sha(r)
    return keys


def _unlisted(cur: Cursor, store: BlobStore, r: dict, sha: str) -> set[int]:
    """收进来的 MP4 段：前后 MARGIN 以内有按时间段删过的窗（不限 App、来源不限或是屏幕，Screenpipe 那边也删了）的，
    文件里有、payload 里没列的帧（按解码顺序从 0 数）。没有这种窗的不数。"""
    if r["source"] != SCREEN or not cur.execute(
            "SELECT 1 FROM erase_scopes WHERE (source IS NULL OR source = %s) AND app IS NULL AND NOT chat"
            " AND t_to > %s AND (t_from IS NULL OR t_from < %s) LIMIT 1",
            (SCREEN, r["t_event"] - MARGIN, (r["t_event_end"] or r["t_event"]) + MARGIN)).fetchone():
        return set()
    return set(range(video.count(store.get_bytes(blob_key(sha))))) - {f["offset_index"] for f in r["payload"]["frames"]}


def rerun(conn: Connection, store: BlobStore, recs: list[dict], max_bytes: int, made: list[str]
          ) -> tuple[set, list[str]]:
    """收件时（同一个事务、拿着 LEDGER_LOCK）：这一批里有落在某次删除的窗里的，对那个窗再跑一遍同一个删除计划，
    只看这一批前后 MARGIN 以内。返回（这次删掉的（身份，t_event）、erase_files 里这次的 key）。"""
    if not recs:
        return set(), []
    lo, hi = min(r["t_event"] for r in recs) - MARGIN, max(r["t_event"] for r in recs) + MARGIN
    screen = any(r["kind"].startswith("screen.") for r in recs)
    sources = {r["source"] for r in recs}
    gone: set = set()
    keys: list[str] = []
    for row in conn.execute("SELECT * FROM erase_scopes WHERE t_to > %s AND (t_from IS NULL OR t_from < %s)"
                            " ORDER BY erase_seq", (lo, hi)).fetchall():
        s = Scope.from_row(row)
        if (s.source and s.source not in sources) or ((s.app is not None or s.chat) and not screen):
            continue
        s = replace(s, t_from=max(lo, s.t_from) if s.t_from else lo, t_to=min(hi, s.end), now=min(hi, s.end))
        if s.t_from >= s.end:
            continue
        p = plan(conn, s)
        if p.empty:
            continue
        p.links = {"runs": sorted({tuple(x) for x in row["links"].get("runs", []) + p.links.get("runs", [])})} \
            if row["chat"] else {}
        _, more, _ = _write(conn, store, p, report(p), {}, BY_INGEST, max_bytes, made)
        keys += more
        gone |= {((r["source_id"], r["kind"], r["ext_id"]), r["t_event"]) for r in p.rows}
    return gone, keys


def sweep(cur: Cursor, shas: list[str]) -> list[str]:
    """这一批引用到的文件里，删掉的（erased_blobs）：又正常用上的，从名单里去掉；又传回来、没有任何记录在用的，删掉。
    只看这一批的：别的采集端刚传上来、批次还没到的文件不碰（那种传上来以后一直没人用的，sweep_stale 一小时后扫）。
    返回 erase_files 里这次的 key（提交以后删文件）。"""
    cur.execute("DELETE FROM erased_blobs e WHERE e.sha256 = ANY(%s)"
                " AND EXISTS (SELECT 1 FROM record_blobs rb WHERE rb.sha256 = e.sha256)", (shas,))
    return _sweep(cur, "b.sha256 = ANY(%s)", [shas])


def sweep_stale(conn: Connection) -> list[str]:
    """删掉的文件又传上来、过了一小时还没有任何记录在用（批次没来，或者那几条被拒收、补删了）：删掉。常驻的投影器每分钟看一次。"""
    with conn.transaction():
        return _sweep(conn.cursor(), "b.created_at < now() - %s", [timedelta(hours=1)])


def _sweep(cur: Cursor, where: str, args: list) -> list[str]:
    gone = [r["sha256"] for r in cur.execute(
        f"DELETE FROM blobs b USING erased_blobs e WHERE b.sha256 = e.sha256 AND {where}"
        " AND NOT EXISTS (SELECT 1 FROM record_blobs rb WHERE rb.sha256 = b.sha256) RETURNING b.sha256", args).fetchall()]
    keys = [blob_key(s) for s in gone]
    _later(cur, keys, None)
    return keys


# ───────────── 提交以后的文件 ─────────────

class Unusable(Exception):
    """新编出来的 MP4 的临时文件用不了（不见了、空的、坏了）。"""


def finish_files(conn: Connection, store: BlobStore, keys: list[str] | None = None,
                 diary: Path | None = None) -> list[tuple[str, str]]:
    """删除提交以后要动的文件（erase_files 里还没做的；keys 给了只做这几个）。先放新的，再删旧的：
      · frames 有值的：新编出来的 MP4，从 tmp/ 放进文件库。放之前核对：字节的指纹就是记下的、帧数和原文件一样；
        已经没有记录用它就不放了，删掉临时文件。临时文件用不了：从原文件照样再编一份（_redo）。
      · inbox/…：去掉删掉的记录的行重写（按行原样筛，不再校验别的）；
      · diary/<天>：重写这一天的日记文件（summary.write_diary；diary 是日记文件夹，不给就等下一次给了的）；
      · blobs/…：删掉（tmp 有值的连临时文件一起删）。又有记录正常引用的不删。换下来的旧 MP4 等投影器 screen_video
        跟过 after_seq，并且从它编的新 MP4 都确实放进了文件库、或者用不着了：同一段里没删的帧，任何时候都有一个文件能读出来
        （新的放进去以前读原文件，video.source）。删之前拿着这一行的锁：删除在锁里从它编新文件时（_source）删不到一半。
    conn 是调用方空着的连接：这里每一项各自提交（行锁、收件的锁做完一项就放）。
    文件已经不在的算做完。一项出错：记下来接着做别的，下次再试。返回出错的 [(key, 原因)]。"""
    if keys is not None and not keys:
        return []
    errors: list[tuple[str, str]] = []
    conn.autocommit = True
    try:
        def todo(publish: bool) -> list[dict]:   # 要删的里面，用不着了的新 MP4（from_key 有值）先删：它们删了，原文件才能删
            return conn.execute("SELECT * FROM erase_files WHERE done_at IS NULL AND frames IS " + ("NOT NULL" if publish else "NULL")
                                + (" AND key = ANY(%s)" if keys is not None else "") + " ORDER BY from_key IS NULL, key",
                                [keys] if keys is not None else []).fetchall()

        def step(key: str, work: Callable[[], None]) -> None:
            try:
                work()
            except Exception as e:  # noqa: BLE001 —— 一个文件坏了不挡别的：记下来，下次再试
                log.warning("删除留下的文件 %s 没做成：%s: %s", key, type(e).__name__, e)
                errors.append((key, f"{type(e).__name__}: {e}"[:500]))

        def put(r: dict) -> None:
            try:
                _publish(conn, store, r)
            except Unusable as e:
                log.warning("新编出来的 MP4 %s 用不了（%s）：从原文件 %s 再编一份", r["key"], e, r["from_key"])
                if (r := _redo(conn, store, r)) is None:
                    return
                _publish(conn, store, r)
            _done(conn, r["key"])

        for r in todo(True):
            step(r["key"], lambda r=r: put(r))
        at = conn.execute("SELECT cursor_seq FROM projections WHERE name = 'screen_video'").fetchone()

        def drop(r: dict) -> None:
            key = r["key"]
            if key.startswith("inbox/"):
                if store.has(key):
                    _strip(conn, store, key)
                _done(conn, key)
                return
            if key.startswith(DIARY):
                if diary is not None:
                    summary.write_diary(conn, diary, date.fromisoformat(key.removeprefix(DIARY)))
                    _done(conn, key)
                return
            if r["after_seq"] and (at is None or at["cursor_seq"] < r["after_seq"]):
                return
            with conn.transaction():
                if not conn.execute("SELECT 1 FROM erase_files WHERE key = %s AND done_at IS NULL FOR UPDATE",
                                    (key,)).fetchone():
                    return
                if conn.execute("SELECT 1 FROM erase_files WHERE from_key = %s AND done_at IS NULL", (key,)).fetchone():
                    return                       # 从它编的新 MP4 还没放进文件库（或者还有人从它读）
                if not conn.execute("SELECT 1 FROM blobs WHERE sha256 = %s", (key.rsplit("/", 1)[1],)).fetchone():
                    store.delete(key)
                if r["tmp"]:
                    Path(r["tmp"]).unlink(missing_ok=True)
                _done(conn, key)

        for r in todo(False):
            step(r["key"], lambda r=r: drop(r))
        if keys is None:
            pending = {r["tmp"] for r in conn.execute("SELECT tmp FROM erase_files WHERE done_at IS NULL AND tmp IS NOT NULL")}
            for f in Path(store.tmp_dir()).glob("erase-*"):
                if str(f) not in pending and time.time() - f.stat().st_mtime > TMP_AGE.total_seconds():
                    f.unlink(missing_ok=True)
    finally:
        conn.autocommit = False
    return errors


def _done(conn: Connection, key: str) -> None:
    conn.execute("UPDATE erase_files SET done_at = now() WHERE key = %s", (key,))


def _publish(conn: Connection, store: BlobStore, r: dict) -> None:
    """新编出来的 MP4（erase_files 的一行）放进文件库。"""
    key, tmp = r["key"], r["tmp"]
    sha = key.rsplit("/", 1)[1]
    if not conn.execute("SELECT 1 FROM record_blobs WHERE sha256 = %s LIMIT 1", (sha,)).fetchone():
        Path(tmp).unlink(missing_ok=True)      # 已经没有记录用它：不放
        return
    if not os.path.exists(tmp):
        if store.has(key):         # 上次放进去了，没来得及记做完
            return
        raise Unusable(f"临时文件不见了：{tmp}")
    data = Path(tmp).read_bytes()
    if sha256_hex(data) != sha:
        raise Unusable(f"临时文件 {tmp} 的指纹和记下的不一样（空的或坏了）")
    if (n := video.count(data)) != r["frames"]:
        raise Unusable(f"临时文件 {tmp} 解出 {n} 帧，原文件有 {r['frames']} 帧")
    store.put_file(key, tmp)


def _redo(conn: Connection, store: BlobStore, r: dict) -> dict | None:
    """新编出来的 MP4 用不了：从原文件（from_key：等新的放进去才删，所以还在）把同样几帧换黑再编一份，
    这一段写一个新版本指向它（编码每次出来的字节都不一样，指纹对不上原来记的，只能写新版本）；用不了的那个从文件表去掉。
    用它的已经不是这一段的当前版本了：不编。用不了的那一行改成要删（_later 那样，tmp、from_key 留着）：
    投影器跟过新版本以前，读图还从原文件读。返回新的那一行（等着放进文件库），或 None。"""
    sha = r["key"].rsplit("/", 1)[1]
    made: list[str] = []
    try:
        with conn.transaction():
            cur = conn.cursor()
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            h = cur.execute(
                "SELECT r.*, b.mime, b.name FROM record_blobs b JOIN records r ON r.seq = b.record_seq"
                " WHERE b.sha256 = %s AND r.kind = %s AND r.erased_by IS NULL AND NOT EXISTS (SELECT 1 FROM records n"
                " WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id AND n.erased_by IS NULL"
                " AND (n.t_captured, n.seq) > (r.t_captured, r.seq))", (sha, VIDEO)).fetchone()
            seq = None
            if h is not None:
                e = _encode(store, r["from_key"], set(r["black"]), made)
                _register(cur, e, h["mime"])
                key = _put_later(cur, e, r["erase_seq"])
                (seq,) = ingest.append_records(conn, store, DEVICE, [_version(
                    h, h["payload"]["frames"], e.sha, h["mime"], h["name"], _ms(datetime.now(timezone.utc)))], MAX_BYTES)
                cur.execute("DELETE FROM record_blobs WHERE sha256 = %s", (sha,))
                cur.execute("DELETE FROM blobs WHERE sha256 = %s", (sha,))
            cur.execute("UPDATE erase_files SET frames = NULL, after_seq = %s WHERE key = %s", (seq, r["key"]))
    except BaseException:
        for m in made:
            Path(m).unlink(missing_ok=True)
        raise
    return h and conn.execute("SELECT * FROM erase_files WHERE key = %s", (key,)).fetchone()


def _strip(conn: Connection, store: BlobStore, key: str) -> None:
    """封存的一批：去掉删掉的记录的行（按身份删的，和窗里删掉的那几版：同一身份、同一个 t_event），其余的行原样。"""
    raw = store.get_bytes(key)
    ids = {identity(r) for _, r in ingest.batch_lines(raw)[1] if r}
    if not ids:
        return
    s, k, x = (list(v) for v in zip(*ids))
    banned = _ids(conn.execute("SELECT source_id, kind, ext_id FROM tombstones WHERE (source_id, kind, ext_id) IN"
                               " (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))", (s, k, x)))
    erased = {((r["source_id"], r["kind"], r["ext_id"]), r["t_event"]) for r in conn.execute(
        "SELECT source_id, kind, ext_id, t_event FROM records WHERE erased_by IS NOT NULL AND (source_id, kind, ext_id) IN"
        " (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))", (s, k, x))}

    def drop(r: dict) -> bool:
        return identity(r) in banned or (identity(r), r["t_event"]) in erased

    if any(drop(r) for _, r in ingest.batch_lines(raw)[1] if r):
        store.replace_bytes(key, ingest.strip_batch(raw, drop))


def clear_titles(conn: Connection) -> int:
    """屏幕上的对话的标题只留到搬运器把窗里的都搬完（晚到的帧只能靠窗口标题认）：搬运器一轮里一张表一张表按编号搬，
    解析出的条目（消息、对话、文档）在帧、界面元素、解析之后。所以收到了晚于窗尾 5 分钟的条目，窗里的就都到了。
    解析不算：一轮里解析先搬完、条目还没搬的时候，晚于窗尾的解析已经到了，窗里的条目还没到。
    之后再送来的，靠以前认出的解析和“同一条再送”认，用不着标题。返回清了几个。"""
    with conn.transaction():
        return conn.execute(
            "UPDATE erase_scopes s SET title = NULL WHERE title IS NOT NULL AND EXISTS (SELECT 1 FROM records r"
            " WHERE r.kind = ANY(%s) AND r.t_event > s.t_to + %s)", (ITEMS, timedelta(minutes=5))).rowcount


# ───────────── 只删图的规则 ─────────────

RULES_TEMPLATE = """# 删除规则

后台（常驻的投影器）每天照这里做一次：某个 App 的截图过了几天，就把图删掉（MP4 里那几帧换成黑帧，帧自带的图删掉），
屏幕上的字、看图描述、每小时和每天的总结都留着。删了找不回来。做完在总账里记一条删除记录。

写法：在下面「## 只删图」里一行一条：`- App 名：过 30 天删图`。App 名照屏幕记录里的写（`/v1/segments` 里的 app）。
整行用 `%%` 包起来的不算（Obsidian 里也看不见）：下面的例子就是这样关掉的，去掉两头的 `%%` 就生效。
「## 只删图」里只能写这种行和空行；写错了这一次不删，一小时以后再看，错在 `local-helper status` 的 erase_rules 一项里。
先看会删多少：`local-helper erase rules`；马上删：`local-helper erase rules --execute`。说明见 docs/删除.md。

## 只删图

%% - WeChat：过 30 天删图 %%
"""

_RULE = re.compile(r"[-*+]\s+(?P<app>\S.*?)\s*[：:]\s*过\s*(?P<days>\d+)\s*天删图")


def load_rules(path: Path, create: bool = False) -> list[Rule]:
    """读规则。文件不在：create 时建一个只有写法说明和一条关掉的例子的（常驻的投影器才建），一条规则都没有。
    认不出的行抛 RulesError。"""
    if not path.exists():
        if create:
            path.write_text(RULES_TEMPLATE, encoding="utf-8")
            log.info("建了删除规则：%s", path)
        return []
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
    """后台活（常驻的投影器进程里单开一个线程，挂在投影器 erase_rules 上），每分钟一次：
    扫掉又传上来、一小时没人用的删掉的文件（sweep_stale），做完删除提交以后没做完的文件（finish_files），
    删掉没提交的批次留下的封存文件（ingest.clean_pending），
    清掉用不着的对话标题；到了时间照删除规则只删图（每天一次）。这几样各做各的，一样出错不挡别的。
    状态（projections.state）：ran_at 上次照规则跑的时间、next_at 下次、rules 几条、erase_seq 和 frames 删除记录的编号和
    删了几帧的图；rules_error 照规则跑出的错（出错一小时以后再试）；files_errors 没做成的文件（下一分钟再试）。"""

    def __init__(self, pool: ConnectionPool, ctx: Ctx, projector: Projector,
                 clock: Callable[[], datetime] | None = None):
        self.pool, self.ctx, self.p = pool, ctx, projector
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def step(self) -> float:
        now = self.clock()
        with self.pool.connection() as conn:
            sweep_stale(conn)
            errors = finish_files(conn, self.ctx.blobs, diary=self.ctx.diary)
            ingest.clean_pending(conn, self.ctx.blobs)
            clear_titles(conn)
            state = load_state(conn, self.p.name)
        state["files_errors"] = [{"key": k, "error": e} for k, e in errors[:20]] or None
        if state.get("next_at") and now < datetime.fromisoformat(state["next_at"]):
            with self.pool.connection() as conn:
                save_state(conn, self.p, {**load_state(conn, self.p.name), "files_errors": state["files_errors"]})
            return TICK
        assert self.ctx.erase_rules is not None
        try:
            rules = load_rules(self.ctx.erase_rules, create=True)
            rep = execute(self.pool, self.ctx.blobs, Scope(rules=rules, now=now), by=BY_RULES, screenpipe=None,
                          diary=self.ctx.diary) if rules else None
            state.update(ran_at=now.isoformat(), next_at=(now + DAILY).isoformat(), rules=len(rules),
                         erase_seq=rep and rep["seq"], frames=rep and rep["frames"], rules_error=None)
        except Exception as e:  # noqa: BLE001 —— 规则写错、编码失败：记下来，一小时以后再试（不每分钟重做一遍）
            log.exception("照删除规则只删图出错，一小时以后再试")
            state.update(next_at=(now + RETRY).isoformat(), rules_error=f"{type(e).__name__}: {e}"[:2000],
                         rules_error_at=now.isoformat())
        with self.pool.connection() as conn:
            save_state(conn, self.p, {**load_state(conn, self.p.name), **state})
        return TICK


class EraseRulesProjector(Projector):
    """删除的后台活（RulesJob）挂在这里：本身不投影任何东西。没给规则文件（ctx.erase_rules，只有 local-helper project 给）
    时没有后台活。"""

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
    elif sc.get("conversation") == INBOX:
        out.append("范围：“秘书”这个固定的对话，到现在为止的消息、主动消息、提醒、留底、推送记录（所有版本，以后再送来拒收）；"
                   "对话本身留着，之后的主动消息照常发进来")
    elif "conversation" in sc:
        out.append(f"范围：秘书的对话 {sc['conversation']}（所有版本，以后再送来拒收）")
    elif "memory" in sc:
        out.append(f"范围：秘书记住的一条 {sc['memory']}（所有版本、记下它的决定记录和你改它的记录，以后再送来拒收；"
                   "它换掉过的那条回到以前的样子）")
        for w in rep["said"]:
            out.append(f"你说它的那句话还留在办的那件事 {w['errand']} 里（不跟着删）；要连那件事一起删：local-helper erase errand {w['errand']}"
                       if "errand" in w else f"你说它的那句话还留在对话 {w['conversation_id']} 第 {w['turn']} 轮里（不跟着删）；"
                       f"要连那句话一起删：local-helper erase conversation --id {w['conversation_id']}（整个对话）")
    elif "errand" in sc:
        out.append(f"范围：办的一件事 {sc['errand']}（他说的话、每一步、由它写出来的决定和更正、检索里的那一篇；所有版本，以后再送来拒收）")
    else:
        where = [f"{sc['from'] or '不限'} 到 {sc['to']}"]
        if "source" in sc:
            where.append(f"来源 {sc['source']}")
        if "app" in sc:
            where.append(f"App {sc['app']}")
        if sc.get("chat"):
            where.append("这个标题的对话")
        out.append("范围：" + "，".join(where) + "（只删落在窗里的版本；这个窗一直有效，以后送来的也补删）")
        if "source" not in sc and "app" not in sc and not sc.get("chat"):
            out.append("注意：没限来源，这个窗对所有来源一直有效：以后手机补传的这段时间里的健康、位置、日历记录，收到时也会被删。"
                       "只想删屏幕记录就加 --source mac:screen")
    if rep.get("learned"):
        out.append(f"从这段对话里的改动学来的习惯 {len(rep['learned'])} 条（{'、'.join(rep['learned'])}），不跟着删；"
                   "要删：local-helper erase memory 编号")
    recs = rep["records"]
    out.append(f"总账：清空 {sum(recs.values())} 条记录（{rep['rows']} 行），内容 {_mb(rep['ledger_bytes'])}"
               + ("：" + "、".join(f"{k} {n}" for k, n in recs.items()) if recs else ""))
    v = rep["videos"]
    out.append(f"图：{rep['frames']} 帧（MP4 里换成黑帧 {v['frames_blacked']} 帧：重新编码 {v['reencoded']} 段、"
               f"整段删 {v['erased']} 段；帧自带的图 {rep['images']} 张）")
    out.append(f"文件库：删 {rep['files']['count']} 个文件，共 {_mb(rep['files']['bytes'])}；改写封存的批次 {rep['batches']} 个")
    if rep["mode"] == "erase":
        s = rep["summaries"]
        out.append(f"投影：{rep['segments']} 个屏幕片段重切，{rep['descriptions']} 条看图描述重写；"
                   f"受影响的总结：小时 {s.get('hour', 0)} 条、天 {s.get('day', 0)} 条（删除时当场删掉，日记跟着改；后台按剩下的资料重写）")
        out.append(f"口述备忘的文字：{rep['transcripts']} 条（删除时当场删掉）")
        out.append(f"扫名字的字：{rep['names']} 条（删除时当场删掉，别的记录里没有的行连同列出的名字一起删）")
        if rep["errands"] and "errand" not in sc:
            out.append(f"办的事：碰到 {rep['errands']} 件，整件一起删（清单、依据里互相抄着填的值和你说的话）")
        m = rep["memory"]
        if m["gone"] or m["kept"]:
            out.append(f"记住的事：{m['gone']} 条跟着删掉；{m['kept']} 条只删从这里来的版本，你亲手改过的那一版留着"
                       "（删完重写 关于我.md、我的习惯.md）")
        t, kept = rep["turns"], rep["scrubbed"]
        if kept:
            out.append(f"改过、问过从这里建的提醒的问答：留着 {len(kept)} 轮（{'、'.join(kept)}），本机写的备注、留底里提到这些提醒的字擦掉；"
                       "你说的话和回答不动，要连它们一起删：" + ("加 --turns" if "turns" in sc else "删那个对话"))
        if "conversation" not in sc:
            out.append(f"引用过这段内容的问答：{t['referencing']} 轮，因此一并删的后面几轮 {t['later']} 轮；"
                       f"引用过的看清单 {t['checks']} 次" + ("（一并删掉）" if t["erased"] else
                                                     ("（没动；加 --turns 一并删掉）" if t["referencing"] or t["checks"] else "")))
    sp = rep["screenpipe"]
    if sp["action"] == "delete-range":
        out.append(f"Screenpipe：{'删了' if done else '会删'} {sp['start']} 到 {sp['end']} 的记录和本机的 MP4、截图"
                   "（跨过边界的 MP4 段它留着，最多 7 天）"
                   + (f"：{json.dumps(sp['result'], ensure_ascii=False)}" if sp.get("result") else ""))
    else:
        out.append(f"Screenpipe：{sp['note']}")
    out.append("删不掉：已经发给云端的（云端按它自己的规则留）")
    return "\n".join(out)


def cli(args, s, pool: ConnectionPool) -> str:
    """local-helper erase …（cli.py 解析好参数）。参数写错：SystemExit。"""
    from .blobstore import make_blobstore

    if args.what == "rules":
        scope = Scope(rules=load_rules(Path(s.erase_rules)))
    elif args.what == "memory":
        scope = Scope(memory=args.id)
    elif args.what == "errand":
        scope = Scope(errand=args.id, turns=args.turns)
    elif args.what == "range":
        scope = Scope(local_time(args.t_from), local_time(args.t_to), args.source, args.app, turns=args.turns)
    else:
        scope = Scope(args.t_from and local_time(args.t_from), args.t_to and local_time(args.t_to), app=args.app,
                      title=args.title, conversation=args.id, turns=args.turns)
    try:
        scope.check()
    except ValueError as e:
        raise SystemExit(f"local-helper erase：{e}") from None
    if not args.execute:
        with pool.connection() as conn:
            return text(report(plan(conn, scope)))
    sp = (httpx.Client(base_url=s.screenpipe_url, timeout=600, headers={"Authorization": f"Bearer {s.screenpipe_token}"})
          if s.screenpipe_token else None)
    by = f"{'删除规则，' if args.what == 'rules' else ''}命令行（{getpass.getuser()}）"
    store = make_blobstore(s)
    out = text(execute(pool, store, scope, by=by, screenpipe=sp, max_bytes=s.max_batch_bytes, diary=ROOT / s.diary_dir,
                       memory_files=memory.Files(pool, store, s.max_batch_bytes, Path(s.about_me), Path(s.habits))))
    if args.what == "errand" and (left := Path(s.errand_dir) / args.id).exists():      # 还没办完，或者没送进总账的
        shutil.rmtree(left)
        out += f"\n这一次的文件夹 {left} 也删了"
    return out
