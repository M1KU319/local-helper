"""彻底删除和只删图（docs/删除.md）。

  local-helper erase range --from 时间 --to 时间 [--source 来源] [--app App] [--turns] [--execute]
  local-helper erase conversation --app App --title 对话标题 [--from …] [--to …] [--turns] [--execute]
  local-helper erase conversation --id 秘书的对话编号 [--turns] [--execute]
  local-helper erase errand 办的那件事的编号 [--turns] [--execute]
  local-helper erase rules [--execute]      只删图的规则（docs/删除规则.md）现在跑一遍；常驻的投影器每天自己跑一次

不加 --execute 只预演：打出会删什么，什么都不改。时间不写时区按这台 Mac 的本地时间。

删的是“时间窗 × 条件”，这个窗一直有效：
  · 一段时间（可再限定来源、App）、屏幕上的一个对话：只删 t_event 落在窗里、符合条件的那几版；窗外的版本不动，以后窗外的新版本照收。
    没写结束时间，窗到下令那一刻为止。窗和条件记进 erase_scopes；以后收件时这一批里有落在窗里的，同一个事务里对这个窗再跑一遍
    同一个删除计划（rerun）：同一条再送来的、删的时候还没搬进来的（界面元素、事件、消息、晚到的 MP4、最近几十秒的帧）都补删。
  · 秘书的一个对话（--id）、引用过被删内容的问答（--turns）：按身份删（所有版本），记进 tombstones，以后再送来拒收。
  · 办的一件事（./do，errand）：按编号删，或者时间窗碰到它的任何一条，都整件删（_errand_all）：提交前的清单、每一格的依据里
    互相抄着填的值和他说的话，删一部分删不干净。由它写出来的决定、更正、留底、检索里的那一篇一起删。它可能还没办完：以后送来的
    每一条都拒收（WHOLE_ERRAND），data/errand/ 里这一次的文件夹提交以后删（errand_folders，drop_errands）。
  · 检查清单上的一行（读到时把那几个字记进 audit.typed）：它的哪一版落在不限来源的窗里，每一版、看它的每一次、照着它说的那几句一起删（_line_checks）。
    文件是他的，不动；还写在上面的，下一次读到又记下来，所以不进拒收名单，预演说清还有几行写在上面。
  · 从被删的东西建出来的提醒，后来在别处的对话里改过、问过的那几轮：算“用到了被删的内容”，带 --turns 跟着删；留着的，
    本机写的备注、留底里提到这些提醒的字擦掉（_scrub：写一个擦掉以后的新版本，旧版本清空），他说的话和回答不动。记下、又说了一遍、
    换掉、撤销被删的记住的事的，建提醒时引着它说看不出算不算那一类的，带着它发出去过的、留着没发的那几轮也是：备注、留底、全文里那一行擦掉。
  · 引着被删的记住的事那一句的：决定记录、更正记录跟着删（_quoting）。
  · 办的事用过被删的内容的（记录、记住的事）：不跟着删（只整件删），逐件报出来（_citing）。
  · 从被删的东西建出来的提醒，他在留着的地方又要过一遍的：不删，改成是那一次要的（_asked_again）。
  · 不限来源的时间窗里说过话的秘书对话：不删，报出是哪几个（_chats）。
删掉的行：编号、时间、来源、种类、ext_id 留着，内容清空（payload 换成 {}、内容指纹换掉、gone 是 true），erased_by 是删除记录的编号。
这是“总账只增不改”唯一的例外。各处的“当前版本”都不算删掉的版本。
  · 文件（帧自带的图、界面元素、邮件原文……）没有别的记录在用的，从文件库删掉，指纹记进 erased_blobs：又传回来、没人引用的，
    收件时扫掉（sweep）；又被新记录正常用上的，从名单里去掉。
  · 屏幕帧在 MP4 段里的那一格换成黑帧（video.black_frames），别的帧不动：段写新版本（同一个 ext_id）指向新文件；
    旧文件等新文件确实放进文件库、投影器 screen_video 跟过这条删除记录再删。段里的帧全黑了就整段删。
  · 封存的批次里去掉它们的行。总账里追加一条删除记录（ledger.erase）；投影器看到它就清掉、重算（projections._forget）。
  · 按时间段删（不限 App、来源不限或是 mac:screen）时，Screenpipe 那边同一段也删（/data/delete-range，local_only）：先提交总账这边的，
    连同窗和“要叫它删哪一段”（screenpipe_ranges），再叫它删（drop_ranges）。断在中间，窗已经记下了，它再送来的收的时候都认得；
    没删成的那一段还在表里，常驻的投影器每分钟再叫。
只删图：帧的记录和字都留着，只删图，帧的各版本记下 image_erased_by。

文件：新编出来的 MP4 先放文件库的 tmp/，数据库提交以后才放进去；要删的、要放的记在 erase_files，提交以后做，
中途断了常驻的投影器下次醒来（一分钟内）接着做（finish_files）。临时文件用不了：从原文件再编一份（_redo）。
日记要重写的那几天记在 diary_days（summary.mark），提交以后写（summary.write_diaries）。这几样、Screenpipe 那边没做完以前，命令和 local-helper status
都说还剩几样（_pending），不算删干净。
“秘书”这个固定的对话（INBOX）只清空，不会没有。

同时在跑的（提交以后，早先开始、晚些才写的，不能把删掉的写回来）：
  · 投影器：一批从读记录到写完都锁着自己在 projections 里的那一行。删除拿了收件的锁就锁 projections 整张表（_quiet）：等它们提交，
    再把写进去的一起删（_write）；之后开始的一批，读到的已经是清空了的记录。
  · 问完模型才写的（描述、总结、转写、扫名字、问答、秘书后台的每一步）：写之前先拿收件的锁，在锁里重新核对读过的东西还在。
  · 收尾：erase_files 的一行、diary_days 的一天各是一个事务，先锁住那一行，再重新读、重新算、做完、记做完。又来一次删除要改同一行的，
    等它做完再重新打开。
  · 文件：放进来并登记（blobstore.keep）、查没有记录在用再删（_drop），都拿着收件的锁。
锁的先后写在 ingest.LEDGER_LOCK 那里。
"""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
from bisect import bisect_left
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Container

import httpx
import zstandard
from psycopg import Connection, Cursor
from psycopg.sql import Literal
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import ingest, video
from .blobstore import BlobStore, blob_key, sync
from .config import Settings
from .errors import where
from .ingest import ERASE, LEDGER_LOCK, identity, sha256_hex
from .projections import Ctx, Projector, errand, load_state, save_state
from .projections.gateway_codes import SOURCE as GW_SOURCE, TURN, GatewayCodesProjector
from .projections.screen import FRAME, MESSAGE, message_key
from .query import parse_time
from .secretary import (AUDIT_ASKED, AUDIT_CHECK, AUDIT_CORRECT, AUDIT_FOLLOWUP, AUDIT_INFERRED, AUDIT_LEARN, AUDIT_MEMO,
                        AUDIT_REMEMBER, AUDIT_TOLD, AUDIT_TYPED, CHECKLIST, CONVERSATION as CHAT_CONVERSATION, CORRECTION, DECISION, FACT, HABIT, INBOX, LEARN,
                        MESSAGE as CHAT_MESSAGE, PROACTIVE, PUSH_SENT, REMINDER, SOURCE as CHAT_SOURCE, VOICE_MEMO, memory)
from .projections import name_scan, summary
from .secretary import uploads
from .secretary.plain import undated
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
BY_TITLE = (("frame_id", [FRAME], "screenpipe_frame_id"), ("semantic_run_id", [RUN], "id"),      # 晚到时要靠对话的标题认的三张表：
            ("semantic_item_id", ITEMS, "id"))        # 搬运器书签里的名字、搬成哪几种记录、payload 里它在 Screenpipe 那边的编号（clear_titles）
KEEP_SOURCES = [CHAT_SOURCE, GW_SOURCE, SOURCE]   # 按时间窗删不碰：秘书的对话和问答（--turns、--id）、删除记录本身。检查清单上的一行例外（_window）
SEGMENT_KINDS = ("screen.segment", "screen.description")
SUMMARY_SPAN = {"screen.hour": ("hour", timedelta(hours=1)), "screen.day": ("day", timedelta(days=1))}
LINK_NEAR = timedelta(minutes=2)    # 指向被删帧的界面事件，在窗前后这么久以内的都找（事件和帧的时间差不多）
PARSE_SLACK = timedelta(minutes=2)  # Screenpipe 截图以后才解析：一次解析建得比挂着它的第一帧晚，最多算这么久
ITEM_SLACK = timedelta(seconds=10)  # 解析出的条目和那次解析是同一个事务建的：时间差不过这么久
MARGIN = timedelta(minutes=10)      # 收件时补删只看这一批前后这么久：晚到的东西和它连着的帧、解析都在这里面
DAILY, RETRY, TICK = timedelta(days=1), timedelta(hours=1), 60.0
TMP_AGE = timedelta(hours=6)        # tmp/ 里删除留下的临时文件放了这么久还没人认领：删
FIRST = 5                           # 每天核对文件库，少了的记下头几个（check_files）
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

    def __post_init__(self) -> None:
        self.chat = self.chat or self.title is not None

    @property
    def windowed(self) -> bool:
        """按时间窗加条件删的：窗一直有效，以后送来的也补删。"""
        return self.rules is None and self.conversation is None and self.memory is None and self.errand is None

    @property
    def end(self) -> datetime:
        return self.t_to or self.now

    def holds(self, source: str, lo: datetime, hi: datetime) -> bool:
        """这个来源、在 lo 到 hi 之间（两头都算）的，碰不碰得到这个窗。"""
        return self.source in (None, source) and lo < self.end and (self.t_from is None or hi >= self.t_from)

    def check(self) -> None:
        """参数写错、合在一起说不通的直接报错：用不上的条件不能不作声就丢掉，他以为只删一段，其实整个删了。"""
        given = [name for name, v in (("--from", self.t_from), ("--to", self.t_to), ("--source", self.source), ("--app", self.app), ("--title", self.title))
                 if v is not None]
        for v, name, what in ((self.conversation, "--id", "整个对话"), (self.memory, "记住的事的编号", "这一条的每一版"), (self.errand, "办的事的编号", "整件")):
            if v is not None and given:
                raise ValueError(f"{name} 不能和 {'、'.join(given)} 一起给：{what}一起删，不能只删一段")
        if self.turns and self.memory is not None:
            raise ValueError("--turns 不能和记住的事一起用：带着这一条的问答，里面那一行都擦掉")
        for name, v in (("--source", self.source), ("--app", self.app), ("--title", self.title), ("--id", self.conversation)):
            if v is not None and not v.strip():
                raise ValueError(f"{name} 是空的")
        if self.title is not None and self.app is None:
            raise ValueError("--title 要和 --app 一起给")
        if self.memory is not None and not re.fullmatch(r"[fh][0-9]{1,9}", self.memory):
            raise ValueError(f"记住的事的编号是 f12、h3 这样的：{self.memory}")
        if self.errand is not None and not ERRAND_ID.fullmatch(self.errand):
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
            return {"conversation": self.conversation, "turns": self.turns}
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
    """一个 MP4 段（当前版本）：这次要换成黑帧的那几帧。whole：换完整段都黑了，或者来源说这一段没了（gone），或者文件坏了、
    解不开（broken），整段删。"""
    head: dict
    seqs: list[int]            # 这一段的所有版本
    sha: str | None            # 当前版本的文件；gone 的没有
    mime: str | None
    name: str | None
    black: set[int]
    frames: list[dict]         # 新版本的 payload.frames：换黑的记上 erased
    whole: bool
    broken: bool


@dataclass
class Plan:
    scope: Scope
    rows: list[dict] = field(default_factory=list)        # 要清空的行
    identity: set = field(default_factory=set)            # 按身份删的（拒收名单）：秘书的对话、问答
    frames: dict = field(default_factory=dict)            # 图要删的帧：（来源，ext_id）→ 时间
    unrecorded: dict = field(default_factory=lambda: {"frames": 0})     # 认不出是谁的、一起删的：MP4 段里列着、总账里没有的帧，靠这种帧才认得出的界面元素、事件
    image_rows: list[int] = field(default_factory=list)   # 只删图：图删了的帧的各版本
    attached: int = 0                                     # 帧自带的图（JPEG / WebP）有几张
    videos: list[Video] = field(default_factory=list)
    unlink: list[int] = field(default_factory=list)       # 这些行的文件引用（record_blobs）全去掉（UNLINKED）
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
    linked: list = field(default_factory=list)            # 删一条记住的事：和它是一条的另外几条的编号（挪来的、挪去的），一起删
    turned: list = field(default_factory=list)            # 同上，他把别的一条改成过这一句的：只删改成它的那几版（和接着它改的），说别的事的留着
    reworded: list = field(default_factory=list)          # 记住的事：从删掉的那几条挪去别处、他亲手改过字的，不跟着删（_reworded）
    said: list = field(default_factory=list)              # 删一条记住的事：它是在哪个对话哪一轮（办哪件事时）说的（那句话不跟着删）
    errands: list = field(default_factory=list)           # 办的事：删了哪几件（整件）
    lines: dict = field(default_factory=lambda: {"erased": 0, "listed": 0})     # 检查清单上的：删了几行，里面几行还写在文件里
    cited: list = field(default_factory=list)             # 办的事：引着、看过被删的内容的，不跟着删（_citing）
    again: list = field(default_factory=list)             # 建它的地方删了、在留着的地方又要过一遍的提醒：是哪几处（_asked_again）
    chats: list = field(default_factory=list)             # 时间窗里说过话的秘书对话：不按时间删，报出来（_chats）
    scrub: list = field(default_factory=list)             # 留着、只擦掉几个字的记录：（写它的设备，擦掉以后的新版本）
    learned: list = field(default_factory=list)           # 删对话：从这里的改动学来的习惯的编号（不跟着删）
    links: dict = field(default_factory=dict)             # 屏幕上的对话：这次认出的解析（存进 erase_scopes）
    screenpipe: dict = field(default_factory=dict)
    fresh: set[int] = field(default_factory=set)          # 收件时补删：这一批刚存的几版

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


PICKED_BY = ("app", "app_name", "window", "title", "conversation", "frame_ext_id", "id")      # 条件里看的几样；解析另看 items


def _whole(cur: Cursor, store: BlobStore, s: Scope) -> str:
    """语句里 r 这一条的 payload，条件（App、标题、窗口、哪一帧、解析里有哪几条）都看它。payload 超过 512 KB 的，搬运器把全文存成它的一个文件
    （role 是 payload），记录里每段字都截短（cut）：要认的字可能正好截掉了，照文件里的认；文件打不开就报错，不当成不符合。
    窗里没有这样的，就是 r.payload 本身。"""
    whole = {}
    for r in cur.execute(
            "SELECT r.seq, b.sha256 FROM record_blobs b JOIN records r ON r.seq = b.record_seq WHERE b.role = 'payload' AND r.kind LIKE 'screen.%%'"
            " AND r.erased_by IS NULL"
            " AND (%s::timestamptz IS NULL OR r.t_event >= %s) AND r.t_event < %s",
            (s.t_from, s.t_from and s.t_from - LINK_NEAR, s.end + LINK_NEAR)).fetchall():
        p = json.loads(zstandard.ZstdDecompressor().decompressobj().decompress(store.get_bytes(blob_key(r["sha256"]))))
        whole[r["seq"]] = {**{k: p[k] for k in PICKED_BY if k in p}, "items": [{"item": i["item"]} for i in p.get("items", [])]}
    if not whole:
        return "r.payload"
    return f"coalesce({Literal(Jsonb(whole)).as_string(cur)}->r.seq::text, r.payload)".replace("%", "%%")


def _window(cur: Cursor, s: Scope, store: BlobStore) -> tuple[set[int], dict, set[int]]:
    """窗里、符合条件、还没删的行（只是这几版）；屏幕上的对话认出的解析；认不出是哪个 App、哪个对话的，算在里面的那几行。"""
    t, args = _time(s)
    payload = _whole(cur, store, s)

    def sel(where: str, a: list) -> set[int]:
        return {r["seq"] for r in cur.execute(f"SELECT r.seq FROM records r WHERE r.erased_by IS NULL{t} AND {where}",
                                              [*args, *a])}

    links: dict = {}
    lost: set[int] = set()
    if s.app is not None:        # 界面元素不写 App，事件不一定写，都靠那一帧认；那一帧没有记录（一直没搬成、还没搬到）：认不出
        alone = "NOT EXISTS (SELECT 1 FROM records f WHERE f.source_id = r.source_id AND f.kind = %s AND f.ext_id = {})"
        lost = (sel("r.kind = %s AND " + alone.format("r.ext_id"), [ELEMENTS, FRAME])
                | sel("r.kind = %s AND r.payload->>'app_name' IS NULL AND r.payload->>'frame_ext_id' IS NOT NULL AND "
                      + alone.format("r.payload->>'frame_ext_id'"), [UI_EVENT, FRAME]))
    if s.chat:
        seqs, links = _chat(cur, s, sel, payload)
    elif s.app is not None:
        seqs = (sel(f"r.kind = %s AND {payload}->>'app' = %s", [FRAME, s.app])
                | sel(f"r.kind = %s AND {payload}->>'app_name' = %s", [UI_EVENT, s.app])
                | sel(f"r.kind LIKE 'screen.%%' AND (r.kind = %s OR r.kind <> ALL(%s)) AND {payload}->>'app' = %s",
                      [RUN, NOT_ITEMS, s.app]))
    else:   # MP4 段不按时间删：里面是一帧一帧的，删到的帧换成黑帧（_videos）
        seqs = (sel("r.kind <> %s AND r.source_id <> ALL(%s)", [VIDEO, KEEP_SOURCES])
                | sel("r.source_id = %s AND r.kind = %s AND r.payload ? 'line'", [CHAT_SOURCE, AUDIT_TYPED]))       # 检查清单上的一行：不在哪个对话里，只有时间认得出它
    if s.runs:   # 这个窗以前删过的记录，窗里的版本又送来了。整段删过的 MP4 段又来了，照样一帧一帧看：这一份里可能多了窗外的帧
        seqs |= sel("r.kind <> %s AND EXISTS (SELECT 1 FROM records e WHERE e.erased_by = ANY(%s) AND e.source_id = r.source_id"
                    " AND e.kind = r.kind AND e.ext_id = r.ext_id)", [VIDEO, s.runs])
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
            f" AND (r.source_id, {payload}->>'frame_ext_id') IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
            (UI_EVENT, lo - LINK_NEAR, s.end + LINK_NEAR, src, ext))}
    return seqs | lost, links, lost - seqs


def _chat(cur: Cursor, s: Scope, sel: Callable[[str, list], set[int]], payload: str) -> tuple[set[int], dict]:
    """屏幕上的一个对话（App + 标题）：对话条目、解析到它的那几次解析和解析出的全部条目（消息、输入框里的草稿……）、
    标题是它的消息、显示着它的帧和这些帧的界面元素、事件。

    帧怎么认（Screenpipe 0.4.58：同一个 App、界面结构一样的画面不再新建解析，新帧挂到原来那次解析上，
    所以画面不动时后来的帧挂着的可能是很久以前建的解析）：窗口标题就是它；或者帧（App 一样）挂着的 Screenpipe 解析编号，
    在同一个编号的各次解析里，取建得不晚于这一帧（留 PARSE_SLACK：解析在截图之后才建）的最近一次，是这个对话的。
    这样 Screenpipe 的库重建以后编号从头数、撞上了，也认得开。
    条目怎么认：它第一次出现的那次解析（run_id）是这个对话的，并且两者时间贴近（同一个事务建的，ITEM_SLACK 以内）。
    一次解析的条目太多，搬运器分成几条（part、parts，别的字段一样）：认出其中一条，同一次的每一条都算。
    标题清空以后（clear_titles）只靠以前认出的条目和解析认。payload 见 _whole。"""
    a, title = s.app, s.title
    t, args = _time(s)
    convs = sel(f"r.kind = %s AND {payload}->>'title' = %s AND {payload}->>'app' = %s", [CONV, title, a]) if title else set()
    fps = [r["ext_id"] for r in cur.execute("SELECT ext_id FROM records WHERE kind = %s AND (seq = ANY(%s) OR erased_by = ANY(%s))",
                                            (CONV, list(convs), s.runs))]
    parse = f"SELECT r.seq, r.t_event, {payload} AS payload FROM records r WHERE r.erased_by IS NULL{t} AND r.kind = '{RUN}'"
    runs = cur.execute(parse + f" AND EXISTS (SELECT 1 FROM jsonb_array_elements({payload}->'items') i WHERE i->>'item' = ANY(%s))",
                       [*args, fps]).fetchall()
    known = {(int(i), int(ms)) for i, ms in s.links.get("runs", [])}
    known |= {(int(r["payload"]["id"]), round(r["t_event"].timestamp() * 1000)) for r in runs}
    ids, mss = [i for i, _ in sorted(known)], [ms for _, ms in sorted(known)]
    runs += cur.execute(parse + " AND r.seq <> ALL(%s) AND EXISTS (SELECT 1 FROM unnest(%s::bigint[], %s::bigint[]) l(id, ms)"
                        " WHERE (r.payload->>'id')::bigint = l.id AND round(extract(epoch FROM r.t_event) * 1000) = l.ms)",
                        [*args, [r["seq"] for r in runs], ids, mss]).fetchall()
    # 同一个编号、不是这个对话的别的解析（比如 Screenpipe 的库重建以后编号撞上的）
    others = cur.execute(   # 种类直接写在语句里：才用得上 records_semantic_run_id（sql/013）
        f"SELECT (r.payload->>'id')::bigint AS id, r.t_event FROM records r WHERE r.kind = '{RUN}' AND r.erased_by IS NULL"
        " AND (r.payload->>'id')::bigint = ANY(%s) AND r.seq <> ALL(%s)", (ids, [r["seq"] for r in runs])).fetchall()
    o_ids, o_mss = [r["id"] for r in others], [round(r["t_event"].timestamp() * 1000) for r in others]
    items = {i["item"] for r in runs for i in r["payload"]["items"]}
    seqs = convs | {r["seq"] for r in runs}
    seqs |= sel("r.kind LIKE 'screen.%%' AND r.kind <> ALL(%s) AND (r.ext_id = ANY(%s)"
                f" OR ({payload}->>'app' = %s AND EXISTS (SELECT 1 FROM unnest(%s::bigint[], %s::bigint[]) l(id, ms)"
                "   WHERE (r.payload->>'run_id')::bigint = l.id AND abs(extract(epoch FROM r.t_event) * 1000 - l.ms) <= %s))"
                + (f" OR (r.kind = %s AND {payload}->>'conversation' = %s AND {payload}->>'app' = %s))" if title else ")"),
                [NOT_ITEMS, list(items), a, ids, mss, ITEM_SLACK.total_seconds() * 1000,
                 *([MESSAGE, title, a] if title else [])])
    frame_ms = "extract(epoch FROM r.t_event) * 1000 + %s"
    linked = (" OR EXISTS (SELECT 1 FROM records e JOIN unnest(%s::bigint[], %s::bigint[]) l(id, ms)"
              " ON (e.payload->>'semantic_run_id')::bigint = l.id WHERE e.kind = 'screen.elements' AND e.source_id = r.source_id"
              f" AND e.ext_id = r.ext_id AND l.ms <= {frame_ms}"
              " AND NOT EXISTS (SELECT 1 FROM unnest(%s::bigint[], %s::bigint[]) o(id, ms)"
              f"   WHERE o.id = l.id AND o.ms > l.ms AND o.ms <= {frame_ms}))")
    slack = PARSE_SLACK.total_seconds() * 1000
    seqs |= sel(f"r.kind = %s AND {payload}->>'app' = %s AND (" + (f"{payload}->>'window' = %s" if title else "FALSE") + linked + ")",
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
         CHAT_SOURCE, [AUDIT_ASKED, AUDIT_INFERRED, AUDIT_REMEMBER, AUDIT_CORRECT, AUDIT_TOLD], conversation, first)))
    reminders = [i[2] for i in ids if i[1] == REMINDER]
    ids |= _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = ANY(%s) AND payload->>'reminder_id' = ANY(%s)",
                            (CHAT_SOURCE, [AUDIT_FOLLOWUP, PROACTIVE, DECISION, CORRECTION], reminders)))
    return ids | _pushes(cur, [i[2] for i in ids if i[1] in (PROACTIVE, TURN)])


def _touched(cur: Cursor, ids: set, lost: dict[str, set[str]] = {}) -> set[tuple[str, int]]:
    """要删的提醒（ids 里的）、不再有的记住的事（lost：编号，_forgotten）后来在哪几轮对话里改过、问过、撤销过：在对话里改的更正记录，
    和认改动的留底（没动、问他的也在里面）。本来就要删的那几轮不算。返回 {(对话, 第几轮)}。
    照时间窗删、--turns 找的时候不用给 lost：记住的事只在说它的那个对话里撤销得了（correct.targets），删说它的那一轮时后面的都在删。"""
    reminders, mids = [i[2] for i in ids if i[:2] == (CHAT_SOURCE, REMINDER)], [*lost]
    if not reminders and not mids:
        return set()
    found = cur.execute(
        "SELECT payload->'where'->>'conversation_id' AS c, (payload->'where'->>'turn')::int AS n FROM records"
        " WHERE erased_by IS NULL AND source_id = %s AND kind = %s AND payload->'where'->>'by' = 'chat'"
        " AND (payload->>'reminder_id' = ANY(%s) OR payload->>'memory_id' = ANY(%s))"
        " UNION SELECT split_part(ext_id, '/', 1), split_part(ext_id, '/', 2)::int FROM records WHERE erased_by IS NULL AND source_id = %s"
        " AND kind = %s AND (payload->'reminder_ids' ?| %s OR payload->'memory_ids' ?| %s)",
        (CHAT_SOURCE, CORRECTION, reminders, mids, CHAT_SOURCE, AUDIT_CORRECT, reminders, mids)).fetchall()
    return {(r["c"], r["n"]) for r in found if (CHAT_SOURCE, AUDIT_CORRECT, f"{r['c']}/{r['n']}") not in ids}


def _noted(cur: Cursor, ids: set, lost: dict[str, set[str]]) -> set[tuple[str, int]]:
    """本机备注里写着不再有的这几条记住的事（lost：编号）的那几轮：记下它的、又说了一遍的、换掉它的、引着它问他的（摘要记住的事的留底里有编号），
    和记下它以前问他的那一轮（after：那一轮的备注里引着还没记的那一句）；建提醒时说看不出算不算它说的那一类的（筛提醒的留底里也有编号）。
    本来就要删的那几轮不算。"""
    mids = [*lost]
    rows = cur.execute(
        f"SELECT DISTINCT split_part(r.ext_id, '/', 1) AS c, n FROM records r, unnest(ARRAY[{_TURN_NO}, (r.payload->>'after')::int]) n"
        " WHERE r.erased_by IS NULL AND r.source_id = %s AND r.kind = ANY(%s) AND (r.payload->'same' ?| %s OR r.payload->'quoted' ?| %s"
        " OR EXISTS (SELECT 1 FROM jsonb_array_elements(r.payload->'made') m WHERE m->>'id' = ANY(%s) OR m->>'replaced' = ANY(%s)))",
        (CHAT_SOURCE, [AUDIT_REMEMBER, AUDIT_ASKED], mids, mids, mids, mids)).fetchall()
    return {(r["c"], r["n"]) for r in rows if r["n"] is not None and not ids & {(CHAT_SOURCE, k, f"{r['c']}/{r['n']}") for k in (AUDIT_REMEMBER, AUDIT_ASKED)}}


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


def _redact_observation(payload: dict, words: set[str]) -> dict:
    """Clear raw attempts and copied labels. Keep independent effects and step completion."""
    def copied(text):
        return isinstance(text, str) and any(word and word in text for word in words)

    clean = {k: v for k, v in payload.items() if k not in ("raw", "outcome", "result")}
    for field in ("found", "inferred"):
        if field in clean:
            clean[field] = []
    if "error" in clean:
        clean["error"] = None
    if "lines" in clean:
        clean["lines"] = [s for s in clean["lines"] if not copied(s)]
    for field in ("unclear", "made"):
        if field in clean:
            clean[field] = [{k: "（已删除）" if k in ("what", "line") and copied(v) else v for k, v in item.items()}
                            if isinstance(item, dict) else item for item in clean[field]]
    return clean


def _scrub(cur: Cursor, ids: set, rows: list[dict]) -> list[tuple[str, dict]]:
    """改过、问过被删的提醒、记住的事的（_touched），备注里写着被删的记住的事的（_noted），带着它的，问为什么时依据里引着它的（gateway.quoting），自己留着的那几轮：本机写进去的那几行
    擦掉，每条记录写一个擦掉以后的新版本，旧版本清空。返回 [(写它的设备, 新版本)]。
      · 秘书网关的那一轮，和同一个对话后面的几轮（发出去的历史里抄着它）：gateway.scrub；
      · 认改动的留底：只留编号（改了哪几条、哪几条提醒）；摘要记住的事的留底：问了他、等他答的那几个字（open）不留；
        筛提醒的留底：备注里引着被删的记住的事的那几行不留；口述备忘里记下了什么的那条消息：括号里引着它的不留（rules.undoubted）；
      · 这一轮发不发云端的那条决定：认出的是什么事不留；
      · 看别的一处改动的时候给模型看过被删的，他说那一处只是那一次的、弄错了的：只留是哪一种（audit.learn 的 kind），模型写的字不留。"""
    from . import sensitive
    from .gateway import quoting, scrub           # 秘书网关也用这个文件
    from .secretary.rules import undoubted
    out: list[tuple[str, dict]] = []

    def again(h: dict, payload: dict) -> None:
        if payload != h["payload"]:
            out.append((h["device_id"], _again(h, payload)))
    lines = _forgotten(cur, rows)
    touched = _touched(cur, ids, lines)
    # Clarifications can quote a candidate without writing it. This is a scrub
    # dependency only, never the basis for deleting another conversation.
    observed = list(lines) + [x for s, k, x in ids if s == CHAT_SOURCE and k == REMINDER]
    if observed:
        touched |= {(h["payload"]["conversation"], h["payload"]["turn"])
                    for h in _heads(cur, "r.source_id=%s AND r.kind=%s AND r.payload->'observed' ?| %s "
                                   "AND r.payload->'outcome'->>'question' IS NOT NULL",
                                   [CHAT_SOURCE, AUDIT_CORRECT, observed])
                    if (CHAT_SOURCE, AUDIT_CORRECT, h["ext_id"]) not in ids}
    texts = {r["t"] for r in cur.execute(
        "SELECT DISTINCT payload->>'text' AS t FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = %s AND ext_id = ANY(%s)",
        (CHAT_SOURCE, REMINDER, [i[2] for i in ids if i[:2] == (CHAT_SOURCE, REMINDER)]))} if observed else set()
    noted = touched | (_noted(cur, ids, lines) if lines else set())
    if observed:
        noted |= {(r["c"], r["n"]) for r in cur.execute(
            f"SELECT DISTINCT split_part(r.ext_id, '/', 1) AS c, {_TURN_NO} AS n FROM records r "
            "WHERE erased_by IS NULL AND source_id=%s AND kind=%s AND payload->'receipt_targets' ?| %s",
            (GW_SOURCE, TURN, observed))}
    carried = {(r["c"], r["n"]) for r in cur.execute(
        f"SELECT DISTINCT split_part(r.ext_id, '/', 1) AS c, {_TURN_NO} AS n FROM records r WHERE r.erased_by IS NULL AND r.source_id = %s AND r.kind = %s"
        " AND (r.payload->'memory'->'facts' ?| %s OR r.payload->'memory'->'habits' ?| %s)", (GW_SOURCE, TURN, [*lines], [*lines]))
        if (GW_SOURCE, TURN, f"{r['c']}/{r['n']}") not in ids} if lines else set()
    said, gone = {x for xs in lines.values() for x in xs}, {r["seq"] for r in rows}
    carried |= {(h["ext_id"].rsplit("/", 1)[0], h["payload"]["turn"]) for h in _heads(
        cur, "r.source_id = %s AND r.kind = %s AND jsonb_array_length(coalesce(r.payload->'why', '[]')) > 0", [GW_SOURCE, TURN])
        if (GW_SOURCE, TURN, h["ext_id"]) not in ids and quoting(h["payload"], said, gone)}
    # Seeing a candidate requires redaction, never ownership of the source or a --turns cascade.
    if observed:
        kinds = [AUDIT_CORRECT, AUDIT_REMEMBER, AUDIT_INFERRED, AUDIT_FOLLOWUP, AUDIT_MEMO]
        for h in _heads(cur, "r.source_id = %s AND r.kind = ANY(%s) AND r.payload->'observed' ?| %s",
                        [CHAT_SOURCE, kinds, observed]):
            if (CHAT_SOURCE, h["kind"], h["ext_id"]) in ids:
                continue
            if h["kind"] == AUDIT_CORRECT and h["ext_id"] in {f"{c}/{n}" for c, n in touched}:
                continue
            again(h, _redact_observation(h["payload"], texts | said))
    for conv in sorted({c for c, _ in noted | carried}):
        ns = {n for c, n in noted if c == conv}
        turns = sorted((h for h in _heads(cur, f"r.source_id = %s AND r.kind = %s AND split_part(r.ext_id, '/', 1) = %s AND {_TURN_NO} >= %s",
                                          [GW_SOURCE, TURN, conv, min(n for c, n in noted | carried if c == conv)]) if (GW_SOURCE, TURN, h["ext_id"]) not in ids),
                       key=lambda h: h["payload"]["turn"])
        clean = scrub([h["payload"] for h in turns], ns, texts, lines, gone, set(observed))
        for h, q in zip(turns, clean):
            again(h, {k: v for k, v in q.items() if k not in ("retrieval", "local_raw", "workflow", "steps", "operations")})
        for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.ext_id = ANY(%s)",
                        [CHAT_SOURCE, AUDIT_CORRECT, [f"{c}/{n}" for c, n in touched if c == conv]]):
            again(h, {**{k: v for k, v in h["payload"].items() if k not in ("outcome", "result")}, "found": [], "made": [{"id": m["id"]} for m in h["payload"]["made"]], "unclear": [], "local_note": None,
                      "erased": True})
        for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.ext_id = ANY(%s)", [CHAT_SOURCE, AUDIT_REMEMBER, [f"{conv}/{n}" for n in ns]]):
            again(h, {**h["payload"], "open": []} if h["payload"].get("open") else h["payload"])
        for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.ext_id = ANY(%s)", [CHAT_SOURCE, AUDIT_ASKED, [f"{conv}/{n}" for n in ns]]):
            if note := h["payload"]["local_note"]:
                again(h, {**h["payload"], "local_note": "\n".join(x for x in note.split("\n") if not any(t in x for t in said))})
        seen = {h["payload"]["turn"]: [sensitive.seen(p["sensitive"], h["payload"]["codes"]) for p in (h["payload"], q)]
                for h, q in zip(turns, clean) if q.get("sensitive")}
        for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.payload->>'point' = 'cloud' AND r.payload->>'conversation_id' = %s"
                             " AND (r.payload->>'turn')::int = ANY(%s)", [CHAT_SOURCE, DECISION, conv, list(seen)]):
            again(h, {**h["payload"], "why": h["payload"]["why"].replace(*seen[h["payload"]["turn"]])})
    gone = [i[2] for i in ids if i[:2] in ((CHAT_SOURCE, CORRECTION), (CHAT_SOURCE, REMINDER))]
    for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.payload->'shown' ?| %s", [CHAT_SOURCE, AUDIT_LEARN, gone]) if gone else []:
        if (CHAT_SOURCE, AUDIT_LEARN, h["ext_id"]) not in ids:
            again(h, {**h["payload"], "shown": [x for x in h["payload"]["shown"] if x not in gone], "drafted": None, "line": None})
    for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.payload ? 'memo'", [CHAT_SOURCE, PROACTIVE]) if said else []:
        if (CHAT_SOURCE, PROACTIVE, h["ext_id"]) not in ids:
            again(h, {**h["payload"], "text": undoubted(h["payload"]["text"], said)})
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


ERRAND_ID = re.compile(r"[0-9-]{1,40}")        # do 起的编号，也是文件夹的名字；认不出的（别的采集端写错的）没有文件夹
WHOLE_ERRAND = (errand.SOURCE, errand.DOC)     # 拒收名单里记一件办的事整件删了：编号是它，以后送来的每一条都拒收（ingest._refuse）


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


def _strands(cur: Cursor) -> tuple[dict[int, tuple], set[tuple[tuple, tuple]]]:
    """记住的事的每一版（总账第几行）是哪一条的哪一截，和哪一截是从哪一截挪来的（memory 的 moved_from）。一条从头到尾多半是一截；他把一条改成了
    别的哪一条的那一句，从那一版起是另一截。删掉了的几版自己算一截。"""
    of = {r["seq"]: (r["ext_id"], r["gone"], *((x["id"], x["seq"]) for x in r["old"] or [])) for r in cur.execute(
        "SELECT seq, ext_id, erased_by IS NOT NULL AS gone, payload->'moved_from' AS old FROM records WHERE source_id = %s AND kind = ANY(%s)",
        (CHAT_SOURCE, [FACT, HABIT]))}
    return of, {(k, of[seq]) for k in of.values() for _, seq in k[2:]}


def _same_memory(cur: Cursor, mid: str) -> tuple[list[str], list[int]]:
    """和这一条是一条的，挪来的、挪去的，一路接下去：（整条都是的编号，含它自己；只有后来改成这一句的那几版才是的，那几版是第几行）。"""
    of, links = _strands(cur)
    out = {k for k in of.values() if k[0] == mid}
    while more := {x for p in links if out & {*p} for x in p} - out:
        out |= more
    other = {k[0] for k in of.values() if not k[1] and k not in out}
    whole = {mid} | {k[0] for k in out if not k[1]} - other
    return sorted(whole), [seq for seq, k in of.items() if k in out and not k[1] and k[0] not in whole]


def _memory_entry(cur: Cursor, mids: list[str]) -> tuple[set, list[dict]]:
    """彻底删一条记住的事（mids：和它是一条的，_same_memory）：（按身份删的：每一条的所有版本、记下它的决定记录和更正记录；按行删的：它引起的
    别的条目的版本——换掉别的那条、撤销它时让别的那条回来的那一版：删完别的那条回到以前的样子）。"""
    ids = {(CHAT_SOURCE, FACT if m.startswith("f") else HABIT, m) for m in mids} | _ids(cur.execute(
        "SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = ANY(%s)"
        " AND payload->>'memory_id' = ANY(%s)", (CHAT_SOURCE, [DECISION, CORRECTION], mids)))
    return ids, _rows_where(cur, "JOIN (SELECT seq FROM records WHERE source_id = %s AND kind = ANY(%s) AND erased_by IS NULL"
                                 " AND payload->'cause'->>'entry' = ANY(%s) AND ext_id <> ALL(%s)) m ON r.seq = m.seq",
                            [CHAT_SOURCE, [FACT, HABIT], mids, mids])


def _reworded(cur: Cursor, erased: set[int]) -> list[str]:
    """从要删的这几版（erased：总账第几行）挪去别处、他亲手改过字的那几条（没有一版要删的）：是他自己写的，留着，预演里列出编号。
    别的一条引起的那几版（被它换掉的、跟着回来的）不算：那一句没删。"""
    of, links = _strands(cur)
    out = {of[r["seq"]] for r in cur.execute("SELECT seq FROM records WHERE seq = ANY(%s) AND payload->'cause'->>'entry' IS NULL", ([*erased],))}
    ids = {k[0] for k in out}
    while more := {new for new, old in links if old in out} - out:
        out |= more
    return sorted(r["ext_id"] for r in cur.execute(
        "SELECT DISTINCT ON (ext_id) ext_id, seq, payload->'origin'->>'by' AS by FROM records WHERE source_id = %s AND kind = ANY(%s) AND ext_id = ANY(%s)"
        " AND erased_by IS NULL ORDER BY ext_id, t_captured DESC, seq DESC", (CHAT_SOURCE, [FACT, HABIT], [*({k[0] for k in out} - ids)]))
        if of[r["seq"]] in out and r["by"] in ("edited", "written"))


def _forgotten(cur: Cursor, rows: list[dict]) -> dict[str, set[str]]:
    """要清空的行（rows）里记住的事：{编号: 不再有的那几句}。别的版本里还有同样一句的不算（换掉它的那条删了，它回到以前的样子）。
    后面写着是哪天说的，去掉那几个字的也算一句：问他的时候引的是没写日子的。"""
    seqs, out = [r["seq"] for r in rows if r["source_id"] == CHAT_SOURCE and r["kind"] in (FACT, HABIT)], {}
    for r in cur.execute("SELECT r.ext_id, r.payload->>'line' AS line FROM records r WHERE r.seq = ANY(%s) AND NOT EXISTS (SELECT 1 FROM records k"
                         " WHERE k.source_id = r.source_id AND k.kind = r.kind AND k.ext_id = r.ext_id AND k.erased_by IS NULL AND k.seq <> ALL(%s)"
                         " AND k.payload->>'line' = r.payload->>'line')", (seqs, seqs)).fetchall():
        out.setdefault(r["ext_id"], set()).update((r["line"], undated(r["line"])))
    return out


def _gave_up(cur: Cursor, rows: list[dict]) -> set:
    """要清空的行里有记住的事（整条的、只删几版的）：说“里面的名字填不上”的那条主动消息（server.gave_up）引着那一句，连同推送记录一起删。"""
    lines = [(mid, x) for mid, xs in _forgotten(cur, rows).items() for x in xs]
    said = _ids(cur.execute("SELECT DISTINCT r.source_id, r.kind, r.ext_id FROM records r JOIN unnest(%s::text[], %s::text[]) m(problem, line)"
                            " ON r.payload->>'problem' = m.problem AND strpos(r.payload->>'text', m.line) > 0"
                            " WHERE r.erased_by IS NULL AND r.source_id = %s AND r.kind = %s",
                            ([f"memory:{mid}" for mid, _ in lines], [x for _, x in lines], CHAT_SOURCE, PROACTIVE)))
    return said | _pushes(cur, [i[2] for i in said])


def _quoting(cur: Cursor, rows: list[dict]) -> set:
    """要清空的行里有记住的事（整条的、只删几版的）：引着不再有的那一句的一起删——指着它的决定记录和更正记录（照它定的时间、压住的消息、
    看着它判断的名字、换掉它的那一条），问“以后都这样吗”时引着它的（照它定的、它还照旧、要换掉它），和归纳时写出过一字不差的一句、没记成习惯的（记成了的见 _followers）。
    办的事写出来的决定跟着那件事（_citing）。"""
    lines = [(mid, x) for mid, xs in _forgotten(cur, rows).items() for x in xs]
    return _ids(cur.execute(
        "SELECT DISTINCT r.source_id, r.kind, r.ext_id FROM records r JOIN unnest(%s::text[], %s::text[]) m(id, line) ON"
        " r.kind = ANY(%s) AND r.payload->'errand'->>'id' IS NULL AND strpos(r.payload::text, trim(BOTH '\"' FROM to_jsonb(m.line)::text)) > 0"
        " AND (r.payload->'refs' @> jsonb_build_array(jsonb_build_object('id', m.id)) OR r.payload->>'memory_id' = m.id"
        "      OR r.payload->'detail'->>'replaced' = m.id)"
        " OR r.kind = %s AND r.payload->>'line' = m.line AND NOT EXISTS (SELECT 1 FROM records k WHERE k.source_id = r.source_id"
        "      AND k.kind = r.kind AND k.ext_id = r.ext_id AND k.payload->>'habit_id' IS NOT NULL)"
        " OR r.kind = %s AND r.payload->'cites' ? m.id AND strpos(concat(r.payload->>'because', r.payload->>'stays'), m.line) > 0"
        " OR r.kind = %s AND m.line IN (r.payload->>'line', r.payload->>'drafted') AND r.payload->>'learn_id' IS NULL"
        " WHERE r.erased_by IS NULL AND r.source_id = %s",
        ([mid for mid, _ in lines], [x for _, x in lines], [DECISION, CORRECTION], LEARN, LEARN, AUDIT_LEARN, CHAT_SOURCE))) if lines else set()


def _citing(cur: Cursor, p: Plan) -> list[dict]:
    """办的事里用过被删的内容的，不跟着删（只整件删，_errand_all）：[{"errand": 编号, "at": [引着它的哪几处]}]，先办的在前。
    引着：依据里写着被删的那条记录、一版不剩的那条记住的事的编号，或者有不再有的那一句原文（没带编号的、抄进清单里的、他自己说的）。
    at 是空的：没引，它查到过、看过（read，写法见 errand/read.py），字可能在它说的话、问 Gemini 的话里。
    屏幕片段、描述、总结在检索里的编号是它的第一帧：里面有删掉的，也算。"""
    lines, summaries = _forgotten(cur, p.rows), _summaries(cur, p.rows)
    marks = sorted(seqs := {r["seq"] for r in p.rows} | {*p.segments} | {s["seq"] for s in summaries})
    gone = {*p.memory["gone"]}
    out: dict[str, list[str]] = {}
    for r in cur.execute(
            "SELECT r.kind, r.ext_id, CASE WHEN r.kind = %s THEN r.payload END AS step, jsonb_path_query_array(r.payload, '$.read[*] ? (@.type() == \"string\")') AS read,"
            " jsonb_path_query_array(r.payload, '$.cites[*].seq ? (@.type() == \"number\")') AS seqs,"
            " jsonb_path_query_array(r.payload, '$.cites[*].id ? (@.type() == \"string\")') AS ids,"
            " EXISTS (SELECT 1 FROM unnest(%s::text[]) l WHERE strpos(r.payload::text, trim(BOTH '\"' FROM to_jsonb(l)::text)) > 0) AS says"
            " FROM records r WHERE r.erased_by IS NULL AND r.source_id = %s AND split_part(r.ext_id, '/', 1) <> ALL(%s) ORDER BY r.seq",
            (errand.STEP, [x for xs in lines.values() for x in xs], errand.SOURCE, p.errands)):
        if r["says"] or not seqs.isdisjoint(r["seqs"]) or not gone.isdisjoint(r["ids"]):
            out.setdefault(errand.id_of(r["ext_id"]), []).append(errand.place(r["kind"], r["step"] or {}))
        elif any(_saw(x, marks, summaries) for x in r["read"]):
            out.setdefault(errand.id_of(r["ext_id"]), [])
    return [{"errand": i, "at": list(dict.fromkeys(xs))} for i, xs in out.items()]


def _saw(x: str, marks: list[int], summaries: list[dict]) -> bool:
    """办事时看过的一样（errand/read.py 的 r71、r250-270、screen:<从>/<到>）里有没有被删的（marks：编号，从小到大；summaries：碰到的总结）。"""
    if m := re.fullmatch(r"r(\d+)(?:-(\d+))?", x):
        i = bisect_left(marks, int(m[1]))
        return i < len(marks) and marks[i] <= int(m[2] or m[1])
    if m := re.fullmatch("screen:(.+)/(.*)", x):
        try:
            a, b = parse_time(m[1]), parse_time(m[2] or None)
        except ValueError:          # 接口也用它认，认不出就没给过总结
            return False
        return any(s["t_end"] > a and (b is None or s["t_start"] < b) for s in summaries)
    return False


def _asked_again(cur: Cursor, ids: set) -> list[tuple[str, dict]]:
    """要删的提醒里，他在留着的一轮对话、一条备忘里又要过一遍的（那时已经有了、没再建，那次的留底 asked_again 里写着照那次说的它该是什么样）：
    不删，改成是那一次要的——写一个新版本，以前的版本清空。什么时候响照它现在的（他后来改过时间）。响过了的、停了的不留。
    返回 [(写它的设备, 新版本)]。"""
    mine = [i[2] for i in ids if i[:2] == (CHAT_SOURCE, REMINDER)]
    last = {r["p"]["reminder_id"]: r["p"] for r in cur.execute(
        "SELECT r.source_id, r.kind, r.ext_id, p FROM records r CROSS JOIN jsonb_array_elements(r.payload->'asked_again') p WHERE r.erased_by IS NULL"
        " AND r.source_id = %s AND r.kind = ANY(%s) AND p->>'reminder_id' = ANY(%s) ORDER BY r.seq",
        (CHAT_SOURCE, [AUDIT_ASKED, AUDIT_MEMO], mine)) if (r["source_id"], r["kind"], r["ext_id"]) not in ids}
    return [(h["device_id"], _again(h, {**last[h["ext_id"]], **{k: p[k] for k in ("due_ms", "tz", "repeat", "status", "fired_ms", "created_ms")}}))
            for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.ext_id = ANY(%s)", [CHAT_SOURCE, REMINDER, [*last]])
            if (p := h["payload"])["status"] == "active" and (p["fired_ms"] is None or p["fired_ms"] < p["due_ms"])]


def _again(h: dict, payload: dict) -> dict:
    """h 这条记录的一个新版本，换成 payload。"""
    return {"source": h["source_id"], "kind": h["kind"], "ext_id": h["ext_id"], "t_event_ms": _ms(h["t_event"]),
            "t_captured_ms": _ms(h["t_captured"]), "tz_offset_min": h["tz_offset_min"], "payload": payload}


def _chats(cur: Cursor, p: Plan) -> list[dict]:
    """按时间段删、不限来源（或只限秘书）的：这段时间里说过话的秘书对话（KEEP_SOURCES 不按时间删）。[{"conversation_id", "last"（窗里最后一句的时刻）}]，新的在前。"""
    t, args = _time(p.scope)
    return [{"conversation_id": r["c"], "last": r["last"].isoformat()} for r in cur.execute(
        "SELECT CASE WHEN r.kind = %s THEN split_part(r.ext_id, '/', 1) ELSE r.payload->>'conversation_id' END AS c, max(r.t_event) AS last"
        f" FROM records r WHERE r.erased_by IS NULL{t} AND (r.source_id = %s AND r.kind = %s OR r.source_id = %s AND r.kind = ANY(%s))"
        " AND r.seq <> ALL(%s) GROUP BY 1 ORDER BY 2 DESC, 1",
        [TURN, *args, GW_SOURCE, TURN, CHAT_SOURCE, [CHAT_MESSAGE, PROACTIVE],
         [r["seq"] for r in p.rows if r["source_id"] in KEEP_SOURCES]])]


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
    """跟着删的（按身份）：挂在要删的决定上的更正记录；要删的更正记录、往后推过的提醒、记忆引出的“以后都这样吗”（chat.learn、看它的
    留底 audit.learn——给模型看过它的也算、问的那条主动消息和推送）。从它学来的习惯不跟着删（是你答了“是”记下的，要删用 erase memory）。
    问一个名字是不是隐私的（names.py，也是 chat.learn）：自己要删的、判断它的那条决定要删的，连同问的消息、你答了以后写的决定。
    要删的习惯是条件到了告诉他的（heartbeat.watched）：看它的每一次、照着它说的那几句。
    要删的提醒、记忆、更正是在没答完的一轮里建的、改的：那一轮说办了什么的那条主动消息（made，secretary/again.py）。"""
    picked = lambda kind: [i[2] for i in ids if i[0] == CHAT_SOURCE and i[1] == kind]   # noqa: E731
    out = _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                           " AND kind = %s AND payload->>'decision_id' = ANY(%s)", (CHAT_SOURCE, CORRECTION, picked(DECISION))))
    fixes = picked(CORRECTION) + [i[2] for i in out]
    cases = fixes + picked(REMINDER)
    learns = cur.execute("SELECT DISTINCT ext_id, payload->>'message_id' AS m FROM records WHERE erased_by IS NULL"
                         " AND source_id = %s AND kind = %s AND (payload->>'correction_id' = ANY(%s) OR payload->'of' ?| %s OR payload->>'habit_id' = ANY(%s)"
                         " OR ext_id = ANY(%s) OR payload->>'decision_id' = ANY(%s))",
                         (CHAT_SOURCE, LEARN, fixes, cases, picked(FACT) + picked(HABIT), picked(LEARN), picked(DECISION))).fetchall()
    said = [r["m"] for r in learns if r["m"]]
    out |= _ids(cur.execute(
        "SELECT DISTINCT m.source_id, m.kind, m.ext_id FROM records m JOIN records x ON x.source_id = m.source_id AND x.erased_by IS NULL"
        " AND (x.kind = %s AND x.ext_id = ANY(%s) AND x.payload->>'conversation_id' = m.payload->>'conversation_id'"
        "      AND x.payload->'turn' = m.payload->'turn'"
        "   OR x.kind = %s AND x.ext_id = ANY(%s) AND x.payload->'where'->>'conversation_id' = m.payload->>'conversation_id'"
        "      AND x.payload->'where'->'turn' = m.payload->'turn'"
        "   OR x.kind = %s AND x.ext_id = concat(m.payload->>'conversation_id', '/', m.payload->>'turn')"
        "      AND (x.payload->'memory_ids' ?| %s OR x.payload->'reminder_ids' ?| %s"
        "           OR EXISTS (SELECT 1 FROM jsonb_array_elements(x.payload->'outcome'->'items') i"
        "                      WHERE i->>'id' = ANY(%s))))"
        " WHERE m.erased_by IS NULL AND m.source_id = %s AND m.kind = %s AND m.payload->>'reason' = 'made'",
        (REMINDER, picked(REMINDER), CORRECTION, fixes, AUDIT_CORRECT, picked(FACT) + picked(HABIT), picked(REMINDER),
         picked(FACT) + picked(HABIT) + picked(REMINDER), CHAT_SOURCE, PROACTIVE)))
    out |= _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = %s AND payload->'detail'->>'learn_id' = ANY(%s)",
                            (CHAT_SOURCE, DECISION, [r["ext_id"] for r in learns])))
    out |= _check_ids(cur, [r["ext_id"] for r in cur.execute("SELECT DISTINCT ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = %s"
                                                             " AND payload->>'item_id' = ANY(%s)", (CHAT_SOURCE, AUDIT_CHECK, picked(HABIT)))])
    return (out | _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL"          # 他说只是那一次的、弄错了的，只是看的时候给模型看过它：那个记号留着（_scrub）
                                   " AND source_id = %s AND kind = %s AND (ext_id = ANY(%s) OR payload->'of' ?| %s"
                                   " OR payload->'shown' ?| %s AND coalesce(payload->>'kind', '') NOT IN ('once', 'wrong') OR payload->>'learn_id' = ANY(%s))",
                                   (CHAT_SOURCE, AUDIT_LEARN, fixes, cases, cases, [r["ext_id"] for r in learns])))
            | {(CHAT_SOURCE, LEARN, r["ext_id"]) for r in learns} | {(CHAT_SOURCE, PROACTIVE, m) for m in said}
            | _pushes(cur, said))


def _said(cur: Cursor, rows: list[dict]) -> list[dict]:
    """按编号删的记住的事（rows：要清空的行）是在哪几个对话、哪一轮（办哪件事时）说的（各版本的来源），先说的在前。"""
    return [{"errand": r["e"]} if r["e"] else {"conversation_id": r["c"], "turn": int(r["t"])} for r in cur.execute(
        "SELECT DISTINCT payload->'origin'->>'conversation_id' AS c, payload->'origin'->>'turn' AS t,"
        " payload->'origin'->'errand'->>'id' AS e FROM records"
        " WHERE source_id = %s AND kind = ANY(%s) AND seq = ANY(%s) AND payload->'origin'->>'by' = 'said'"
        " ORDER BY 1, 2, 3", (CHAT_SOURCE, [FACT, HABIT], [r["seq"] for r in rows]))]


def _check_ids(cur: Cursor, checks: list[str]) -> set:
    """看清单的这几次：留底、它发出的主动消息和那条决定记录、推送记录。"""
    ids = {(CHAT_SOURCE, AUDIT_CHECK, c) for c in checks}
    said = [r["m"] for r in cur.execute("SELECT DISTINCT payload->>'message_id' AS m FROM records WHERE source_id = %s"
                                        " AND kind = %s AND ext_id = ANY(%s) AND payload->>'message_id' IS NOT NULL",
                                        (CHAT_SOURCE, AUDIT_CHECK, checks))]
    told = _ids(cur.execute("SELECT DISTINCT source_id, kind, ext_id FROM records WHERE erased_by IS NULL AND source_id = %s"
                            " AND kind = %s AND payload->>'message_id' = ANY(%s)", (CHAT_SOURCE, DECISION, said)))
    return ids | told | {(CHAT_SOURCE, PROACTIVE, m) for m in said} | _pushes(cur, said)


def _line_checks(cur: Cursor, lines: list[str]) -> set:
    """检查清单上的这几行（audit.typed 的编号：checklist/那一行的编号），看它们的每一次：留底里抄着那一行，说的话是照着它说的。"""
    return _check_ids(cur, [r["ext_id"] for r in cur.execute(
        "SELECT DISTINCT ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = %s AND %s || '/' || (payload->>'item_id') = ANY(%s)",
        (CHAT_SOURCE, AUDIT_CHECK, CHECKLIST, lines))])


def _references(cur: Cursor, erased: list[dict]) -> tuple[list[tuple[str, int]], list[str]]:
    """引用过被删内容的（erased：被删的行，带 seq、source_id、kind、t_event）：秘书网关的每一轮、看清单的每一次
    （当前版本的 found；判据见 _hit）。返回（[(对话, 第几轮)], [看清单的 ext_id]）。"""
    rows = cur.execute(
        "SELECT r.source_id, r.kind, r.ext_id, (r.payload->'found') || coalesce(r.payload->'read_refs','[]'::jsonb)"
        " AS found FROM records r WHERE r.erased_by IS NULL"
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
    """引用判据（删除时找引用过的问答 _references、判断过的名字 _names_from、写问答之前查 touches_erased，共用这一份）：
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
    """总账现在最大的编号。先读总账、后写的，读以前记下它：之后的删除记录编号都比它大（写总账都拿收件的锁）。"""
    return conn.execute("SELECT coalesce(max(seq), 0) AS n FROM public.records").fetchone()["n"]      # 整本总账，不看读的人看得到哪些


def wiped(conn: Connection | Cursor, since: int) -> bool:
    """since 以后有没有哪条记录被彻底删了（erased_by 是那次删除记录的编号）。先读总账、（问完模型）再写的，写之前拿着收件的锁查：
    有就不写，重新读（gateway.Stale）。不管删的和它读的相不相干：要它一条条报读过什么，漏报一条就把删掉的写回来了。"""
    return conn.execute("SELECT 1 FROM public.records WHERE erased_by > %s LIMIT 1", (since,)).fetchone() is not None


def touches_erased(conn: Connection | Cursor, found: list[dict] | None, since: int) -> bool:
    """写一轮问答之前，调用方拿着收件的锁查：它用到的资料（found）
    有没有被 since 以后的删除删掉（判据 _hit，和删除时找引用过的问答一样）。删除那一刻它还没写进总账，删除命令找不到它，
    只能写的时候自己认。不看带没带 --turns：那是删不删已经写好的几轮；还没写的，写进去就是把删掉的又写回来。"""
    if not found:
        return False
    erases = conn.execute("SELECT r.seq, l.segment_starts FROM records r JOIN erase_lists l ON l.erase_seq = r.seq"
                          " WHERE r.source_id = %s AND r.kind = %s AND r.seq > %s", (SOURCE, ERASE, since)).fetchall()
    if not erases:
        return False
    erased = conn.execute("SELECT seq, source_id, kind, t_event FROM records WHERE erased_by = ANY(%s)",
                          ([e["seq"] for e in erases],)).fetchall()
    hit = _hit(conn, found, erased, {x for e in erases for x in e["segment_starts"]})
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
        "SELECT r.seq, r.source_id, r.kind, r.ext_id, r.t_event, r.batch_sha256,"
        " octet_length(r.payload::text) AS size, CASE WHEN r.kind = %s THEN r.payload END AS message"
        f" FROM records r {join} WHERE r.erased_by IS NULL ORDER BY r.seq", [MESSAGE, *args]).fetchall()


# 哪一段（seq）列着哪一帧（x）、那一帧还没换黑：段的当前版本，和来源后来又送过一版（少列了、说没了）的以前那几版。
# 只删图的规则用：每天跑，不把每一段都翻一遍
LISTED = f"""(SELECT source_id, frame_ext_id AS x, video_seq AS seq FROM screen_frame_video UNION
 SELECT v.source_id, f->>'ext_id', v.seq FROM records v CROSS JOIN jsonb_array_elements(v.payload->'frames') f
 WHERE v.kind = '{VIDEO}' AND v.erased_by IS NULL AND NOT v.gone AND EXISTS (SELECT 1 FROM records n
   WHERE n.source_id = v.source_id AND n.kind = v.kind AND n.ext_id = v.ext_id AND n.erased_by IS NULL
   AND n.device_id <> '{DEVICE}' AND (n.t_captured, n.seq) > (v.t_captured, v.seq)))"""


def _rule_frames(cur: Cursor, s: Scope, store: BlobStore) -> tuple[dict, set[tuple[str, str]]]:
    """只删图的规则挑出的帧（来源，ext_id）→ 时间：那个 App 的、过了天数的、图还在的（还在某个 MP4 段里没换黑，或者自带着图：role 是
    original 的文件）；段里列着、没有记录的，认不出是哪个 App，过了最短的那个天数就算（本来就查不到，换黑不丢东西）。另给这种帧在哪些段里。"""
    if not s.rules:
        return {}, set()
    out, payload = {}, _whole(cur, store, s)
    for rule in s.rules:
        args = (FRAME, rule.app, s.now - timedelta(days=rule.days))
        for r in cur.execute(
                f"SELECT r.source_id, r.ext_id, r.t_event FROM {LISTED} v JOIN records r ON r.source_id = v.source_id"
                f" AND r.kind = %s AND r.ext_id = v.x WHERE r.erased_by IS NULL AND {payload}->>'app' = %s"
                " AND r.t_event < %s UNION SELECT r.source_id, r.ext_id, r.t_event FROM record_blobs b JOIN records r"
                " ON r.seq = b.record_seq WHERE b.role = 'original' AND r.kind = %s AND r.erased_by IS NULL"
                f" AND {payload}->>'app' = %s AND r.t_event < %s",
                args + args):
            out[(r["source_id"], r["ext_id"])] = r["t_event"]
    lost, where = _strangers(cur, Scope(t_to=s.now - timedelta(days=min(r.days for r in s.rules))),
                             f"SELECT * FROM records WHERE seq IN (SELECT v.seq FROM {LISTED} v WHERE NOT EXISTS (SELECT 1 FROM records f"
                             " WHERE f.source_id = v.source_id AND f.kind = %s AND f.ext_id = v.x))", [FRAME])
    return {**out, **lost}, where


def _unrecorded(cur: Cursor, segments: str, args: list) -> list[dict]:
    """MP4 段（segments 这个查询：source_id、ext_id、t_event、t_event_end、payload）里列着、总账里从来没有记录的帧：它那一行一直
    搬不过来（搬运器的 stuck），或者还没搬到。返回一行一帧：key（来源，ext_id）、spot（_spot）、segment、是什么时候的（lo 到 hi：
    照段里写的 timestamp；没写、认不出，就是这一段的起止之间）、记没记着换黑了。"""
    out = []
    for r in cur.execute(
            f"SELECT v.source_id, v.ext_id, v.t_event AS lo, coalesce(v.t_event_end, v.t_event) AS hi, f FROM ({segments}) v"
            " CROSS JOIN jsonb_array_elements(v.payload->'frames') f WHERE NOT EXISTS (SELECT 1 FROM records r"
            " WHERE r.source_id = v.source_id AND r.kind = %s AND r.ext_id = f->>'ext_id')", [*args, FRAME]):
        f, lo, hi = r["f"], r["lo"], r["hi"]
        try:
            t = datetime.fromisoformat(f["timestamp"])
            lo, hi = (t, t) if t.tzinfo else (lo, hi)
        except (KeyError, TypeError, ValueError):
            pass
        out.append({"key": (r["source_id"], f["ext_id"]), "spot": _spot(f), "segment": (r["source_id"], r["ext_id"]),
                    "lo": lo, "hi": hi, "erased": bool(f.get("erased"))})
    return out


def _strangers(cur: Cursor, s: Scope, segments: str, args: list) -> tuple[dict, set[tuple[str, str]]]:
    """总账里的这些段列着、没有记录、落在窗里的帧：认不出是哪个 App、哪个对话的，算在要删的里面。
    返回（来源，ext_id）→ 时间，和它们在哪些段里。"""
    found = [f for f in _unrecorded(cur, segments, args) if not f["erased"] and s.holds(f["key"][0], f["lo"], f["hi"])]
    return {f["key"]: f["lo"] for f in found}, {f["segment"] for f in found}


def _spot(f: dict) -> tuple[str, int]:
    """段里列着的一帧：哪一帧、在 MP4 的第几帧（同一帧可以列几遍，每一处都换）。"""
    return f["ext_id"], f["offset_index"]


def _listing(versions: list[dict]) -> dict[tuple[str, int], dict]:
    """一段的各版（从旧到新）一共列着哪几帧，每一帧照最新列着它的那一版。来源后来的一版可以少列（那边它的行没了），画面还在文件里。"""
    return {_spot(f): f for r in versions if not r["gone"] for f in r["payload"]["frames"]}


def _blackened(frames: list[dict], listing: dict, hit: set) -> list[dict]:
    """这一段新的 payload.frames：换黑的记上 erased；换黑了、这一版没列的补在后面（不补的话，下次又当成没换过）。"""
    return ([{**f, "erased": True} if _spot(f) in hit else f for f in frames]
            + [{**listing[x], "erased": True} for x in sorted(hit - {_spot(f) for f in frames}, key=lambda x: x[1])])


def _videos(cur: Cursor, frames: dict, segments: set[tuple[str, str]], store: BlobStore, broken: Container[str]) -> list[Video]:
    """这些帧在哪些 MP4 段里，按总账、不等投影器；没删的各版列着的都算（_listing）。segments：另外还要看的段（_strangers 找到的）。
    broken：试过、解不开的文件（文件库的 key，Encoder.broken）：里面的帧换不了黑，留着就是没删，这一段整段删。"""
    out = []
    for source in {f[0] for f in frames}:
        times = [t for (src, _), t in frames.items() if src == source]
        versions: dict[str, list[dict]] = {}
        for r in cur.execute(
                "SELECT r.* FROM records r WHERE r.source_id = %s AND r.kind = %s AND r.erased_by IS NULL AND r.ext_id IN"
                " (SELECT o.ext_id FROM records o WHERE o.source_id = %s AND o.kind = %s AND o.erased_by IS NULL AND (o.ext_id = ANY(%s)"
                " OR o.t_event <= %s AND coalesce(o.t_event_end, o.t_event) >= %s)) ORDER BY r.ext_id, r.t_captured, r.seq",
                (source, VIDEO, source, VIDEO, [x for src, x in segments if src == source], max(times), min(times))).fetchall():
            versions.setdefault(r["ext_id"], []).append(r)
        for rows in versions.values():
            h, listing = rows[-1], _listing(rows)
            hit = {x for x, f in listing.items() if not f.get("erased") and (source, x[0]) in frames}
            if not hit:
                continue
            new = _blackened([] if h["gone"] else h["payload"]["frames"], listing, hit)
            b = {"sha256": None, "mime": None, "name": None} if h["gone"] else cur.execute(
                "SELECT sha256, mime, name FROM record_blobs WHERE record_seq = %s AND role = 'original'", (h["seq"],)).fetchone()
            dark = all(f.get("erased") for f in new)
            bad = not dark and video.source(cur, store, b["sha256"])[0] in broken
            out.append(Video(h, [r["seq"] for r in rows], b["sha256"], b["mime"], b["name"], {x[1] for x in hit}, new, dark or bad, bad))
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
    return {"action": "delete-range", **_range(s.t_from, s.end)}


def _range(t_from: datetime, t_to: datetime) -> dict:
    """delete-range 的起止。它按 BETWEEN 删（两头都算）：结束减 1 毫秒，和这边的前闭后开一样。"""
    return {"start": t_from.astimezone(timezone.utc).isoformat(), "end": (t_to - timedelta(milliseconds=1)).astimezone(timezone.utc).isoformat()}


def plan(conn: Connection, s: Scope, store: BlobStore, broken: Container[str] = ()) -> Plan:
    """算出会删什么。只读。store：看截短了的记录的全文（_whole）。broken：真删时试出来解不开的 MP4（_videos）；预演不编码，认不出来。"""
    cur = conn.cursor()
    p = Plan(s, screenpipe=_screenpipe(s))
    if s.rules is not None:
        return _images(cur, p, store, broken)
    if s.memory is not None:
        same, part = _same_memory(cur, s.memory)
        p.identity, caused = _memory_entry(cur, same)
        turned = _rows_where(cur, "JOIN unnest(%s::bigint[]) w(seq) ON r.seq = w.seq", [part])
        p.rows = _merge(_rows(cur, p.identity), caused, turned)
        p.said, p.linked, p.turned = _said(cur, p.rows), [m for m in same if m != s.memory], sorted({r["ext_id"] for r in turned})
    elif s.conversation is not None:
        p.identity = _secretary_conversation(cur, s.conversation)
        p.rows = _merge(_rows(cur, p.identity), _memory_from(cur, s.conversation, 1))
    elif s.errand is None:
        seqs, p.links, lost = _window(cur, s, store)
        p.rows = _rows_where(cur, "JOIN unnest(%s::bigint[]) w(seq) ON r.seq = w.seq", [list(seqs)])
        p.unrecorded.update(Counter(r["kind"] for r in p.rows if r["seq"] in lost))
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
    if lines := sorted({r["ext_id"] for r in p.rows if r["kind"] == AUDIT_TYPED}):       # 每一版都抄着那几个字，删一版删不干净
        ids = _line_checks(cur, lines)
        p.identity = p.identity | ids
        p.rows = _merge(p.rows, _rows(cur, ids | {(CHAT_SOURCE, AUDIT_TYPED, x) for x in lines}))
        listed = cur.execute("SELECT count(*) AS n FROM (SELECT DISTINCT ON (ext_id) payload->>'gone' AS gone FROM records WHERE source_id = %s AND kind = %s"
                             " AND ext_id = ANY(%s) AND erased_by IS NULL ORDER BY ext_id, seq DESC) l WHERE gone = 'false'", (CHAT_SOURCE, AUDIT_TYPED, lines)).fetchone()["n"]
        p.lines = {"erased": len(lines), "listed": listed}
    if s.seq is None and s.memory is None:
        turns, checks = _references(cur, p.rows)
        used = {(c, n) for c, n in turns if (GW_SOURCE, TURN, f"{c}/{n}") not in p.identity} | _touched(cur, p.identity)       # 删的那个对话自己的几轮不算
        first, ids = _from_turns(cur, p.identity, used)
        gone = {i[2] for i in ids - p.identity if i[:2] == (GW_SOURCE, TURN)}
        p.turns = {"referencing": len(used), "later": len(gone - {f"{c}/{n}" for c, n in used}), "checks": len(checks)}
        if s.turns and (used or checks):
            ids = ids | _check_ids(cur, checks)
            p.identity = p.identity | ids
            p.rows = _merge(p.rows, _rows(cur, ids), *(_memory_from(cur, c, n) for c, n in first.items()))
    if s.seq is None and (names := _names_from(cur, p.rows) - p.identity):    # 看着这些原文判断过的名字：不用 --turns
        p.identity = p.identity | names
        p.rows = _merge(p.rows, _rows(cur, names))
    if told := (_gave_up(cur, p.rows) | _quoting(cur, p.rows)) - p.identity:
        p.identity = p.identity | told
        p.rows = _merge(p.rows, _rows(cur, told))
    if more := _followers(cur, p.identity) - p.identity:
        p.identity = p.identity | more
        p.rows = _merge(p.rows, _rows(cur, more))
    if s.conversation is not None:
        p.learned = _learned(cur, [i[2] for i in p.identity if i[0] == CHAT_SOURCE and i[1] == CORRECTION])
    again = _asked_again(cur, p.identity)
    p.identity = p.identity - {(x["source"], x["kind"], x["ext_id"]) for _, x in again}
    p.again = [{"conversation_id": x["payload"]["conversation_id"], "turn": x["payload"]["turn"]} for _, x in again]
    p.scrub = again + _scrub(cur, p.identity, p.rows)
    p.rows = _merge(p.rows, _rows(cur, p.scrubbed))
    _finish_plan(cur, p, store, broken)
    if s.seq is None:
        p.cited = _citing(cur, p)
    if s.windowed and s.seq is None and s.app is None and s.source in (None, CHAT_SOURCE, GW_SOURCE):
        p.chats = _chats(cur, p)
    return p


def _learned(cur: Cursor, fixes: list[str]) -> list[str]:
    """从这些改动学来的习惯（你答“以后都这样吗”记下的，挪到「关于我」的也算）：不跟着删，预演里列出编号。"""
    return sorted({r["ext_id"] for r in cur.execute(
        "SELECT DISTINCT ext_id FROM records WHERE erased_by IS NULL AND source_id = %s AND kind = ANY(%s)"
        " AND payload->'origin'->>'correction_id' = ANY(%s)", (CHAT_SOURCE, [FACT, HABIT], fixes))}, key=lambda m: (int(m[1:]), m))


def _images(cur: Cursor, p: Plan, store: BlobStore, broken: Container[str]) -> Plan:
    p.frames, segments = _rule_frames(cur, p.scope, store)
    p.videos = _videos(cur, p.frames, segments, store, broken)
    whole = {(v.head["source_id"], VIDEO, v.head["ext_id"]) for v in p.videos if v.whole}
    p.rows = _rows(cur, whole)
    attached = cur.execute(
        "SELECT r.seq, r.source_id, r.ext_id, EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq = r.seq AND b.role = 'original') AS has"
        " FROM records r WHERE r.kind = %s AND r.erased_by IS NULL AND (r.source_id, r.ext_id) IN"
        " (SELECT * FROM unnest(%s::text[], %s::text[]))",
        (FRAME, [f[0] for f in p.frames], [f[1] for f in p.frames])).fetchall()
    p.attached = sum(r["has"] for r in attached)
    done = ({(r["source_id"], r["ext_id"]) for r in attached if r["has"]}
            | {(v.head["source_id"], f["ext_id"]) for v in p.videos for f in v.frames if f["offset_index"] in v.black})
    p.frames = {k: t for k, t in p.frames.items() if k in done}
    p.unrecorded["frames"] = len(p.frames.keys() - {(r["source_id"], r["ext_id"]) for r in attached})
    p.image_rows = [r["seq"] for r in attached if (r["source_id"], r["ext_id"]) in done]
    return _finish_plan(cur, p, store, broken, videos=False)


# 去掉哪些文件引用（Plan.unlink，Plan.image_rows）：删掉的行的全去掉；只删图的帧只去掉图，全文文件（role 是 payload）是字，留着
UNLINKED = "(rb.record_seq = ANY(%s) OR rb.record_seq = ANY(%s) AND rb.role = 'original')"


def _finish_plan(cur: Cursor, p: Plan, store: BlobStore, broken: Container[str], videos: bool = True) -> Plan:
    """文件、批次、受影响的投影、要换进检索的消息。"""
    s = p.scope
    if videos:
        lost, segments = {}, set()
        if s.windowed:
            lost, segments = _strangers(cur, s, "SELECT * FROM records WHERE kind = %s AND erased_by IS NULL AND NOT gone AND t_event < %s"
                                        " AND (%s::timestamptz IS NULL OR coalesce(t_event_end, t_event) > %s)",       # 段尾只到毫秒，帧写到微秒
                                        [VIDEO, s.end, s.t_from, s.t_from and s.t_from - timedelta(milliseconds=1)])
        p.videos = _videos(cur, {**p.frames, **lost}, segments, store, broken)
        black = {(v.head["source_id"], f["ext_id"]) for v in p.videos for f in v.frames if f["offset_index"] in v.black}
        lost = {k: t for k, t in lost.items() if k in black}      # 别的在后来的一版里已经换黑了
        p.frames.update(lost)
        p.unrecorded["frames"] = len(lost)
        whole = {(v.head["source_id"], VIDEO, v.head["ext_id"]) for v in p.videos if v.whole}
        if whole:
            p.rows = sorted({r["seq"]: r for r in p.rows + _rows(cur, whole)}.values(), key=lambda r: r["seq"])
        p.attached = cur.execute("SELECT count(*) AS n FROM record_blobs b JOIN records r ON r.seq = b.record_seq"
                                 " WHERE b.role = 'original' AND r.kind = %s AND r.seq = ANY(%s)", (FRAME, [r["seq"] for r in p.rows])
                                 ).fetchone()["n"]
    p.unlink = sorted({r["seq"] for r in p.rows} | {x for v in p.videos for x in v.seqs})
    shas = [r["sha256"] for r in cur.execute(f"SELECT DISTINCT rb.sha256 FROM record_blobs rb WHERE {UNLINKED}", (p.unlink, p.image_rows))]
    p.files = cur.execute(
        "SELECT b.sha256, b.byte_size FROM blobs b WHERE b.sha256 = ANY(%s) AND NOT EXISTS (SELECT 1 FROM record_blobs rb"
        f" WHERE rb.sha256 = b.sha256 AND NOT {UNLINKED}) ORDER BY b.sha256", (shas, p.unlink, p.image_rows)).fetchall()
    if p.rows:
        # 封存的批次：被删的行是从哪一批收的；另外，有重复行的批次（同一条记录又送来一遍）里也可能有它们，都看：
        # 不照时间挑，批次的时刻是开事务的时候，和谁先拿到锁不一定一样，钟也会往回拨
        p.batches = cur.execute(
            "SELECT batch_sha256, object_key, byte_size FROM batches WHERE batch_sha256 = ANY(%s)"
            " OR new_records < record_count ORDER BY object_key", (list({r["batch_sha256"] for r in p.rows}),)).fetchall()
    if s.rules is None:
        frame_seqs = [r["seq"] for r in p.rows if r["kind"] == FRAME]
        p.segments = [r["first"] for r in cur.execute("SELECT frame_seqs[1] AS first FROM screen_segments"
                                                      " WHERE frame_seqs && %s::bigint[]", (frame_seqs,))]
        p.descriptions = cur.execute("SELECT count(*) AS n FROM screen_descriptions WHERE frame_seqs && %s::bigint[]",
                                     (frame_seqs,)).fetchone()["n"]
        p.summaries = dict(Counter(x["level"] for x in _summaries(cur, p.rows)))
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
        if ours := {r["seq"] for r in p.rows if r["kind"] in (FACT, HABIT)}:
            p.reworded = _reworded(cur, ours)
    return p


def report(p: Plan) -> dict:
    """会删（删了）多少：预演打出来的、删除记录里写的。不含被删的内容。cited 里那几格的名字只打出来，不进删除记录（_write）。"""
    heads = {i: i[1] for i in _ids(p.rows) - p.scrubbed}
    return {
        "mode": "images" if p.scope.rules is not None else "erase",
        "scope": p.scope.describe(),
        "records": dict(sorted(Counter(heads.values()).items())),
        "rows": len(p.rows),
        "ledger_bytes": sum(r["size"] for r in p.rows),
        "frames": len(p.frames),
        "unrecorded": p.unrecorded,
        "images": p.attached,
        "videos": {"reencoded": sum(not v.whole for v in p.videos), "erased": sum(v.whole for v in p.videos),
                   "broken": sum(v.broken for v in p.videos), "frames_blacked": sum(len(v.black) for v in p.videos)},
        "files": {"count": len(p.files), "bytes": sum(f["byte_size"] for f in p.files)},
        "batches": len(p.batches),
        "segments": len(p.segments),
        "descriptions": p.descriptions,
        "summaries": p.summaries,
        "turns": {**p.turns, "erased": bool(p.scope.turns and (p.turns["referencing"] or p.turns["checks"]))},
        "scrubbed": sorted(x for _, kind, x in p.scrubbed if kind == TURN),     # 留着、擦掉了几个字的问答：对话/第几轮
        "transcripts": p.transcripts,
        "names": p.names,
        "memory": {k: len(v) for k, v in p.memory.items()},
        "memory_kept": p.memory["kept"],
        "errands": len(p.errands),
        "lines": p.lines,
        "cited": p.cited,
        "reworded": p.reworded,
        "again": p.again,
        "chats": p.chats,
        **({"said": p.said, "linked": p.linked, "turned": p.turned} if p.scope.memory is not None else {}),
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


def _why(e: subprocess.SubprocessError | ValueError) -> str:
    return (f"{e.cmd[0]} 退出码 {e.returncode}" if isinstance(e, subprocess.CalledProcessError)
            else f"{e.cmd[0]} {e.timeout:.0f} 秒没做完" if isinstance(e, subprocess.TimeoutExpired) else str(e))


class Broken(Exception):
    """文件库里的 src 这个 MP4 坏了、解不开（video.unreadable），换不了黑。"""

    def __init__(self, src: str, why: str):
        super().__init__(f"MP4 {src} 坏了、解不开，换不了黑：{why}")
        self.src = src


class Undone(Exception):
    """文件库里的 src 这个 MP4 这一次没换成黑，看不出是文件坏了：编码器没起来、太忙、没做完。"""

    def __init__(self, src: str, why: str):
        super().__init__(f"MP4 {src} 这一次没换成黑：{why}。看不出文件有坏，是编码没做成；什么都没动，可以再来一次")
        self.src = src


class NotReady(Exception):
    """拿着收件的锁才发现还要数、要编这几份（wants）：事务退回去、放开锁，做好（Encoder.prepare）再从头来。"""

    def __init__(self, wants: list[tuple[str, set[int] | None]]):
        super().__init__("换黑的 MP4 还没编好")
        self.wants = wants


class Encoder:
    """换黑编出来的 MP4。编一段约 1 秒，坏文件能拖两分钟，不能拿着收件的锁做：锁外编好放在这里，锁里照那时的总账算出要哪几份，
    正好编过的才用。锁里要的还没编：outside 是 True 的抛 NotReady，False 的（调用方早就拿着锁，或者只差几段）当场编。
    一份是（从文件库的哪个 key 编，换黑哪几帧）；哪几帧是 None：只数这个文件有几帧。
    做不成的：文件坏了，记进 broken、抛 Broken（总账里的一段：调用方退回去再算一遍，plan 见到 broken 就整段删）；不是，抛 Undone。
    编出来的先在文件库的 tmp/：commit 以后用上的归 erase_files 管，close 删掉别的。"""

    def __init__(self, store: BlobStore, outside: bool):
        self.store, self.outside = store, outside
        self.ready: dict[tuple, Encoded | int] = {}
        self.broken: dict[str, Broken] = {}
        self.made: list[str] = []
        self.taken: set[str] = set()         # 这一次事务里用上的临时文件
        self.kept: set[str] = set()

    def prepare(self, wants: list[tuple[str, set[int] | None]]) -> None:
        for src, black in wants:
            if src in self.broken:
                raise self.broken[src]
            key = src, None if black is None else frozenset(black)
            if key not in self.ready:
                try:
                    self.ready[key] = video.count(self.store.get_bytes(src)) if black is None else _encode(self.store, src, black, self.made)
                except (subprocess.SubprocessError, ValueError) as e:
                    if not video.unreadable(self.store.get_bytes(src)):
                        raise Undone(src, _why(e)) from e
                    self.broken[src] = Broken(src, _why(e))
                    raise self.broken[src] from e

    def ahead(self, wants: list[tuple[str, set[int] | None]]) -> None:
        """拿锁以前先做。坏了的记进 broken，锁里算的时候见到；文件没了的（另一次删除正好把它换下来、删掉了）留到锁里，照那时的文件编。"""
        for w in wants:
            try:
                self.prepare([w])
            except Broken:
                continue
            except FileNotFoundError:
                self.outside = False

    def take(self, wants: list[tuple[str, set[int] | None]]) -> list:
        """锁里取：换黑的是 Encoded，只数的是几帧。"""
        keys = [(src, None if black is None else frozenset(black)) for src, black in wants]
        if self.outside and (missing := [w for w, k in zip(wants, keys) if k not in self.ready and w[0] not in self.broken]):
            raise NotReady(missing)
        self.prepare(wants)
        out = [self.ready[k] for k in keys]
        self.taken |= {e.path for e in out if isinstance(e, Encoded)}
        return out

    def commit(self) -> None:
        self.kept = self.taken

    def close(self) -> None:
        for path in self.made:
            if path not in self.kept:
                Path(path).unlink(missing_ok=True)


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
    sync(path)
    sync(store.tmp_dir())
    return Encoded(path, sha256_hex(out), len(out), src, sorted(black), frames)


def _later(cur: Cursor, keys: list[str], seq: int | None, after: int | None = None) -> None:
    """提交以后删、改写这些文件（after：等投影器 screen_video 跟过这一条）。同一个 key 正在收尾（_claim 锁着那一行）：等它做完，再重新打开。
    erase_files 的一行：frames 有值的是要放进文件库的新 MP4；frames 空的是要删的。还没放进去的新 MP4 又要删
    （这一段又删了几帧，或者整段删了）：这一行改成要删，tmp、from_key 留着：删的时候连临时文件一起删；
    删以前（投影器跟上以前）读图还认得出原文件（video.source），原文件也等它删了才删。"""
    cur.executemany("INSERT INTO erase_files (key, erase_seq, after_seq) VALUES (%s, %s, %s) ON CONFLICT (key)"
                    " DO UPDATE SET erase_seq = EXCLUDED.erase_seq, after_seq = EXCLUDED.after_seq, frames = NULL,"
                    " dropping_at = NULL, done_at = NULL", [(k, seq, after) for k in sorted(keys)])


def drop_files(cur: Cursor, shas: list[str]) -> list[str]:
    """没有记录在用的文件（调用方在收件的锁里查过）：去掉登记，记下提交以后删。返回 erase_files 里这次的 key。
    已经没有登记的不管：别处去掉的，文件删过了、或者正等着删，再记一遍就成了“没见过这个文件”。"""
    keys = [blob_key(r["sha256"]) for r in cur.execute("DELETE FROM blobs WHERE sha256 = ANY(%s) RETURNING sha256", (shas,))]
    _later(cur, keys, None)
    return keys


def _register(cur: Cursor, e: Encoded, mime: str | None) -> None:
    """新编出来的 MP4 登记进文件表（引用它的记录写进去以前）。"""
    cur.execute("INSERT INTO blobs (sha256, byte_size, mime) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (e.sha, e.size, mime or "video/mp4"))


def _put_later(cur: Cursor, e: Encoded, seq: int | None) -> str:
    """新编出来的 MP4 提交以后从 tmp/ 放进文件库。返回它的 key。同一个文件把同样几帧换黑，每次编出来的一模一样（video.black_frames），
    所以这个 key 可能有过一行（这一段又搬来一遍；放进去以后又删掉过）：重新打开，放这一份。
    那一行还没做完、另有一份临时文件的，那一份在这里就删掉：一行只记着一份，换下来的没有谁再会删。没提交成也不要紧：
    那一行还指着它，放的时候发现不见了，从原文件再编一份（_redo）。"""
    key = blob_key(e.sha)
    old = cur.execute("SELECT tmp FROM erase_files WHERE key = %s AND done_at IS NULL FOR UPDATE", (key,)).fetchone()
    if old and old["tmp"] and old["tmp"] != e.path:
        Path(old["tmp"]).unlink(missing_ok=True)
    cur.execute("INSERT INTO erase_files (key, erase_seq, tmp, from_key, black, frames) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (key)"
                " DO UPDATE SET erase_seq = EXCLUDED.erase_seq, tmp = EXCLUDED.tmp, from_key = EXCLUDED.from_key, black = EXCLUDED.black,"
                " frames = EXCLUDED.frames, after_seq = NULL, dropping_at = NULL, done_at = NULL", (key, seq, e.path, e.src, e.black, e.frames))
    return key


def _version(h: dict, frames: list[dict], sha: str, mime: str | None, name: str | None, now: int) -> dict:
    """MP4 段的新版本（同一个 ext_id）：指向新文件。"""
    return {"source": h["source_id"], "kind": VIDEO, "ext_id": h["ext_id"], "t_event_ms": _ms(h["t_event"]),
            "t_event_end_ms": h["t_event_end"] and _ms(h["t_event_end"]), "tz_offset_min": h["tz_offset_min"],
            "t_captured_ms": max(now, _ms(h["t_captured"]) + 1), "payload": {**h["payload"], "frames": frames},
            "blobs": [{"sha256": sha, "role": "original", "mime": mime, "name": name}]}


def _write(conn: Connection, store: BlobStore, p: Plan, rep: dict, encoder: Encoder, by: str, max_bytes: int) -> tuple[int, list[str]]:
    """一个事务里（调用方拿着 LEDGER_LOCK，锁着 projections：_quiet）：MP4 段的新版本和删除记录写进总账，清空被删的行，去掉文件引用，
    清掉投影出来的（_clear_projected），记下要放进、要删的文件、要改写的批次、要重写的日记、拒收名单、窗、要叫 Screenpipe 删的那一段。
    返回（删除记录的编号，erase_files 里这次的 key）。"""
    cur = conn.cursor()
    now = _ms(datetime.now(timezone.utc))
    lines, publish = [], []
    todo = [v for v in p.videos if not v.whole]
    for v, e in zip(todo, encoder.take(_wants(cur, store, todo))):
        _register(cur, e, v.mime)
        publish.append(e)
        lines.append(_version(v.head, v.frames, e.sha, v.mime, v.name, now))
    tz = int(datetime.now().astimezone().utcoffset().total_seconds() // 60)
    lines.append({"source": SOURCE, "kind": ERASE, "ext_id": f"{now}-{secrets.token_hex(4)}", "t_event_ms": now,
                  "t_captured_ms": now, "tz_offset_min": tz, "payload": {"by": by, **rep, "cited": [{**x, "at": len(x["at"])} for x in rep["cited"]]}})
    for device in sorted({d for d, _ in p.scrub}):
        ingest.append_records(conn, store, device, [x for d, x in p.scrub if d == device], max_bytes)
    seq = ingest.append_records(conn, store, DEVICE, lines, max_bytes)[-1]
    cur.execute("INSERT INTO erase_lists (erase_seq, segment_starts, reindex) VALUES (%s, %s, %s)", (seq, p.segments, p.reindex))

    erased = [r["seq"] for r in p.rows]
    # Use the original labels while still inside the erase transaction. Never modify a preview.
    dependencies = [r for r in p.rows if r["source_id"] == CHAT_SOURCE and r["kind"] in (REMINDER, HABIT, FACT)]
    if dependencies:
        jobs = cur.execute("SELECT record_seq, step, result FROM job_steps WHERE result->'observed' ?| %s FOR UPDATE",
                           ([r["ext_id"] for r in dependencies],)).fetchall()
        if jobs:
            words = {r["word"] for r in cur.execute("SELECT coalesce(payload->>'line',payload->>'text') AS word"
                     " FROM records WHERE seq = ANY(%s)", ([r["seq"] for r in dependencies],))}
            cur.executemany("UPDATE job_steps SET result=%s WHERE record_seq=%s AND step=%s",
                            [(Jsonb(_redact_observation(j["result"], words)), j["record_seq"], j["step"]) for j in jobs])
    cur.execute("UPDATE records SET payload = '{}', gone = true, content_sha256 = 'erased:' || seq, erased_by = %s"
                " WHERE seq = ANY(%s)", (seq, erased))
    cur.execute("UPDATE records SET image_erased_by = %s WHERE seq = ANY(%s) AND image_erased_by IS NULL", (seq, p.image_rows))      # 以前删过图的那几版，记着的是那一次
    cur.execute(f"DELETE FROM record_blobs rb WHERE {UNLINKED}", (p.unlink, p.image_rows))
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
                    " ON CONFLICT DO NOTHING", [(*i, seq) for i in [*p.identity, *((*WHOLE_ERRAND, x) for x in p.errands)]])
    cur.executemany("INSERT INTO errand_folders (errand_id) VALUES (%s) ON CONFLICT DO NOTHING",
                    [(x,) for x in p.errands if ERRAND_ID.fullmatch(x)])
    _clear_projected(cur, p)
    s = p.scope
    if s.windowed and s.seq is None:
        cur.execute("INSERT INTO erase_scopes (erase_seq, runs, t_from, t_to, source, app, title, chat, links)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (seq, [seq], s.t_from, s.end, s.source, s.app, s.title, s.chat, Jsonb(p.links)))
    elif s.windowed:
        cur.execute("UPDATE erase_scopes SET runs = array_append(runs, %s), links = %s WHERE erase_seq = %s",
                    (seq, Jsonb(p.links), s.seq))
    if p.screenpipe["action"] is not None:
        cur.execute("INSERT INTO screenpipe_ranges (erase_seq, t_from, t_to) VALUES (%s, %s, %s)", (seq, s.t_from, s.end))
    keys = [blob_key(f) for f in files] + [b["object_key"] for b in p.batches] + new
    return seq, keys


def _wants(cur: Connection | Cursor, store: BlobStore, videos: list[Video]) -> list[tuple[str, set[int]]]:
    """这几段要从哪个文件编、换黑哪几帧（Encoder）。新 MP4 还在 tmp/ 等着放进去时，是编它的原文件，那份里换黑了的也算上。"""
    out = []
    for v in videos:
        src, extra = video.source(cur, store, v.sha)
        out.append((src, v.black | set(extra)))
    return out


# 投影器写的、后台活写的，一行出自一条记录（record_seq）、带着它的内容的表。chat_turns 也有 record_seq，里面只有编号，不用当场清
BY_RECORD = ("ts_points", "events", "voice_transcripts", "memo_screens", "errand_seen", "job_steps", "gateway_codes",
             "chat_conversations", "chat_reminders", "projection_errors")


def _quiet(conn: Connection) -> None:
    """拿了收件的锁以后、算删什么以前：等投影器正在跑的那一批都提交，到这个事务提交为止不让新的一批开始。
    它们早把内容读进了内存，不等的话，会在删除提交以后把删掉的写进检索、向量。锁整张表：还没有自己那一行的投影器（第一次跑）也挡得住。
    只挡写和锁行的，读（/v1/status）照常。投影器问模型不在事务里（projections.run_projector），这里等的只是写库。"""
    conn.execute("LOCK TABLE projections IN EXCLUSIVE MODE")


def _clear_projected(cur: Cursor, p: Plan) -> None:
    """投影出来的当场清，不等投影器：删除一返回，取记录、检索、总结都不带。投影器之后照常按删完的总账重算、重建，结果一样。
      · 检索、向量里的（_unindex），别的一行出自一条记录的（BY_RECORD）：被删记录的那几行，出错记录也是；片段的错记在它的第一帧上；
      · 扫名字的字（name_scan.forget）：被删记录的那一行，别的记录里都没有的行和列出的名字；
      · 记住的事的两个文件各版里有哪几条（memory.forget）：被删的那几条的编号和摘要；
      · 被删的帧所在的 10 分钟里按 10 分钟算的那几种（屏幕片段、看图描述、总结、转写：search.BUCKET_DOCS），和检索投影器 flush 删的一样；
      · 被删的帧、备忘所在的小时、天的总结（_drop_summaries），连同它们在检索、向量里的行；日记提交以后重写；
      · 屏幕片段、看图描述两张表（screen_segments、screen_descriptions）：被删的帧所在的 10 分钟当场重切，
        对不上新片段的描述删掉——就是这两个投影器自己的 clear、flush；没变的片段、它的描述不动，变了的片段由后台活照留下的帧重新描述；
      · 擦过几个字的问答（p.scrub）：代号对照当场换成新版本的，别的对话发出前最后一查（gateway）中间不缺它们。"""
    erased = [r["seq"] for r in p.rows]
    for table in BY_RECORD:
        cur.execute(f"DELETE FROM {table} WHERE record_seq = ANY(%s)", (erased,))      # 表名来自代码里的常量
    _unindex(cur, "WHERE d.record_seq = ANY(%s)", [erased])
    cur.execute("DELETE FROM projection_errors WHERE record_seq = ANY(%s)", (p.segments,))
    name_scan.forget(cur, erased)
    memory.forget(cur, sorted({(r["kind"], r["ext_id"]) for r in p.rows if r["kind"] in memory.KINDS}))
    shots = [r for r in p.rows if r["kind"] == FRAME]
    spans = sorted({(r["source_id"], bucket_of(r["t_event"])) for r in shots})
    _unindex(cur, "USING unnest(%s::text[], %s::timestamptz[]) b(s, t) WHERE d.source_id = b.s"
                  " AND d.kind = ANY(%s) AND d.t_event >= b.t AND d.t_event < b.t + %s",
             [[x[0] for x in spans], [x[1] for x in spans], BUCKET_DOCS, BUCKET])
    summary.mark(cur, _drop_summaries(cur, [r for r in p.rows if r["seq"] not in p.fresh]))      # 刚收进来的从没进过总结
    if shots:
        for proj in (ScreenSegmentsProjector(), ScreenDescriptionsProjector()):
            proj.clear(cur, {}, [r["seq"] for r in shots])
            proj.flush(cur)
    codes = GatewayCodesProjector()
    for h in _heads(cur, "r.source_id = %s AND r.kind = %s AND r.ext_id = ANY(%s)",
                    [GW_SOURCE, TURN, [x for _, kind, x in p.scrubbed if kind == TURN]]):
        codes.clear(cur, h, [])
        codes.project(None, cur, h)


def _unindex(cur: Cursor, which: str, args: list) -> None:
    """从检索、向量里删掉这几篇，连同缓存里它们的字算出来的向量（别的地方还有同样一段字的留着）。"""
    cur.execute(f"DELETE FROM search_docs d {which}", args)            # which 来自代码里的常量
    texts = [r["text_sha256"] for r in cur.execute(f"DELETE FROM chunks d {which} RETURNING d.text_sha256", args).fetchall()]
    cur.execute("DELETE FROM embed_cache e WHERE e.text_sha256 = ANY(%s) AND NOT EXISTS"
                " (SELECT 1 FROM chunks c WHERE c.text_sha256 = e.text_sha256)", (texts,))


_AT_BUCKETS = "EXISTS (SELECT 1 FROM unnest(%s::timestamptz[]) b(t) WHERE s.t_start < b.t + %s AND s.t_end > b.t)"


def _in_summaries(rows: list[dict]) -> list[dict]:
    """被删的行里进总结的：屏幕帧、口述备忘。"""
    return [r for r in rows if r["kind"] in (FRAME, VOICE_MEMO)]


def _summaries(cur: Cursor, rows: list[dict]) -> list[dict]:
    """被删的行碰到的小时、天的总结。"""
    return cur.execute(f"SELECT level, seq, t_start, t_end FROM screen_summaries s WHERE {_AT_BUCKETS}", (_buckets(_in_summaries(rows)), BUCKET)).fetchall()


def _buckets(rows: list[dict]) -> list[datetime]:
    """这些记录所在的 10 分钟（投影器 screen_summaries 按它找要重算的小时、天）。"""
    return sorted({bucket_of(r["t_event"]) for r in rows})


def _drop_summaries(cur: Cursor, rows: list[dict]) -> list:
    """被删的帧、备忘所在的小时、天的总结删掉，连同它们在检索、向量里的行。删哪些和投影器 screen_summaries 一样：
    碰到这些记录所在的 10 分钟的小时、天（它在资料变了时删、重做；这些记录删了，资料就变了）。返回日记要重写的那几天。"""
    gone = cur.execute(f"DELETE FROM screen_summaries s WHERE {_AT_BUCKETS} RETURNING s.source_id, s.level, s.t_start, s.day",
                       (_buckets(_in_summaries(rows)), BUCKET)).fetchall()
    ids = [[g["source_id"] for g in gone], [summary.HOUR if g["level"] == "hour" else summary.DAY for g in gone],
           [summary.ext_id(g["t_start"]) for g in gone]]
    _unindex(cur, "USING unnest(%s::text[], %s::text[], %s::text[]) g(s, k, x)"
                  " WHERE d.source_id = g.s AND d.kind = g.k AND d.ext_id = g.x", ids)
    return sorted({g["day"] for g in gone})


def execute(pool: ConnectionPool, store: BlobStore, s: Scope, *, by: str, screenpipe: httpx.Client | None,
            max_bytes: int = MAX_BYTES, diary: Path | None = None, errands: Path | None = None,
            memory_files: memory.Files | None = None) -> dict:
    """真删。返回 report()，另加 seq（删除记录的编号；什么都没删是 None）。
    pending 是提交以后还没做完的（_pending）：没做完以前不算删干净了，常驻的投影器接着做；errors 是没做成的和原因：
    提交了就是删了，后面哪一步出错都照样返回编号，不抛（数据库断了才抛：还剩几样也数不出来，编号在日志里）。
    diary：日记文件夹（Settings.diary_dir）：删掉了总结的那几天，提交以后马上重写日记；不给就留给常驻的投影器（一分钟内）。
    errands：办的事的文件夹（Settings.errand_dir）：删掉的那几件，提交以后马上删它的文件夹（folders 是删了哪几个）；不给同上。
    memory_files：秘书记住的事的两个文件：删之前读回、重写（你刚改的先记下，每一行都写上编号：删完再读，有编号的才认得出是删掉的那几条），
    删完照剩下的重写；整个过程拿着 MEMORY_LOCK
    （入口这时读回会等着：删到一半读回，会把刚回到以前样子的那一条当成你删掉的）。"""
    with memory.locked(pool) if memory_files else nullcontext() as conn:
        if memory_files:
            memory.push(memory_files, conn)
            ours = memory.ours(conn)
        out = _execute(pool, store, s, by=by, screenpipe=screenpipe, max_bytes=max_bytes, diary=diary, errands=errands)
        if memory_files and out["seq"] is not None:
            each(conn, out["errors"], "重写 关于我.md、我的习惯.md", lambda: memory.push(memory_files, conn, ours))
    if out["seq"] is not None and out["screenpipe"]["action"] is not None:      # 它可能很久才回：这边的都做完了、放开了记忆的锁再叫
        with pool.connection() as conn:
            told, errors = each(conn, out["errors"], _theirs(out["seq"]), lambda: drop_ranges(conn, screenpipe)) or ({}, [])
            out["errors"] += errors
            out["screenpipe"].update(result=told.get(out["seq"]), error=dict(out["errors"]).get(_theirs(out["seq"])))
            out["pending"] = _pending(conn)
    return out


def each(conn: Connection, errors: list[tuple[str, str]], what: str, work: Callable[[], Any]) -> Any:
    """各做各的几样里的一样：出错记进 errors（what，只写类型和行号），返回 None，调用方接着做下一样。
    数据库断了照样抛：后面几样也做不成。"""
    try:
        return work()
    except Exception as e:  # noqa: BLE001
        if conn.broken:
            raise
        log.error("%s出错：%s", what, where(e))
        errors.append((what, where(e)))


def _execute(pool: ConnectionPool, store: BlobStore, s: Scope, *, by: str, screenpipe: httpx.Client | None,
             max_bytes: int, diary: Path | None, errands: Path | None) -> dict:
    s.check()
    with pool.connection() as conn:
        p = plan(conn, s, store)
    if p.screenpipe["action"] is not None and screenpipe is None:   # 在做任何事以前
        raise NotConfigured("按时间段删要连同 Screenpipe 那边一起删：在 .env 里设 SCREENPIPE_TOKEN（搬运器用的那个）")
    unsent = s.errand is not None and errands is not None and (errands / s.errand).exists()    # 办的事一条都没送进来：文件夹里有
    if p.empty and not s.windowed and not unsent:   # 按时间窗删的没东西也要记下这个窗：删的时候还没搬进来的，以后补删
        return {**report(p), "seq": None}
    encoder = Encoder(store, outside=False)
    try:
        # 重新编码慢：放在拿锁以前做；拿了锁再算一遍，对不上的那几段在锁里补做
        with pool.connection() as conn:
            wants = _wants(conn, store, [v for v in p.videos if not v.whole])
        encoder.ahead(wants)
        while True:
            try:
                with pool.connection() as conn, conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
                    t0 = time.monotonic()
                    _quiet(conn)
                    p = plan(conn, s, store, encoder.broken)
                    rep = report(p)
                    seq, keys = _write(conn, store, p, rep, encoder, by, max_bytes)
                    held = time.monotonic() - t0
                encoder.commit()
                break
            except Broken:          # 锁里补做的一段才认出是坏的：退回来了，记在 encoder.broken 里，再算一遍，整段删
                continue
    finally:
        encoder.close()
    log.info("删除记录 %d：%d 条记录、%d 帧的图、%d 个文件；拿着收件的锁 %.1f 秒", seq, len(_ids(p.rows)), len(p.frames),
             len(p.files), held)
    errors: list[tuple[str, str]] = []
    folders: list[str] = []
    with pool.connection() as conn:
        errors += each(conn, errors, "删除留下的文件", lambda: finish_files(conn, store, keys)) or []
        if diary is not None:
            errors += each(conn, errors, "重写日记", lambda: summary.write_diaries(conn, diary)) or []
        if errands is not None:
            folders, more = each(conn, errors, "办的事的文件夹", lambda: drop_errands(conn, errands)) or ([], [])
            errors += more
        left = _pending(conn)
    return {**rep, "seq": seq, "locked_s": round(held, 2), "folders": folders, "pending": left, "errors": errors}


def _pending(conn: Connection) -> dict:
    """提交以后还没做完的：要改写的封存批次、要放进去的新 MP4、要删的文件、要重写的日记、办的事的文件夹没删干净的、
    要叫 Screenpipe 删的时间段各几个。"""
    return conn.execute(
        "SELECT count(*) FILTER (WHERE starts_with(key, 'inbox/')) AS batches, count(*) FILTER (WHERE frames IS NOT NULL) AS videos,"
        " count(*) FILTER (WHERE starts_with(key, 'blobs/') AND frames IS NULL) AS files, (SELECT count(*) FROM diary_days) AS diary_days,"
        " (SELECT count(*) FROM errand_folders) AS errand_folders, (SELECT count(*) FROM screenpipe_ranges) AS screenpipe"
        " FROM erase_files WHERE done_at IS NULL").fetchone()


def screenpipe_client(s: Settings) -> httpx.Client | None:
    """Screenpipe 的本机接口；没配 SCREENPIPE_TOKEN 是 None。开着系统代理也不走代理（httpx 连 127.0.0.1 都会走）。"""
    return httpx.Client(base_url=s.screenpipe_url, timeout=600, headers={"Authorization": f"Bearer {s.screenpipe_token}"},
                        trust_env=False) if s.screenpipe_token else None


def _theirs(seq: int) -> str:
    return f"Screenpipe 那边（删除记录 {seq}）"


def drop_ranges(conn: Connection, screenpipe: httpx.Client | None) -> tuple[dict[int, dict], list[tuple[str, str]]]:
    """叫 Screenpipe 把它那边的删掉（screenpipe_ranges 里的每一段），它回了删好了才去掉那一行。连不上、超时、回了错、回答认不出的都不算：
    留着下次再叫；同一段删两遍没有害处。conn 是调用方空着的连接，等它回答的时候不开着事务。
    local_only：连同本机的 MP4、截图文件一起删（不加只删库里的行，文件成了以后谁都不清的孤儿）。
    返回（{删除记录的编号: 它回的}，没删成的 [(哪一段, 原因)]）。"""
    with conn.transaction():
        todo = conn.execute("SELECT * FROM screenpipe_ranges ORDER BY erase_seq").fetchall()
    done, errors = {}, []
    for r in todo:
        try:
            if screenpipe is None:
                raise NotConfigured("没设 SCREENPIPE_TOKEN")
            answer = screenpipe.post("/data/delete-range", json={**_range(r["t_from"], r["t_to"]), "local_only": True})
            answer.raise_for_status()
            if not isinstance(said := answer.json(), dict):
                raise ValueError("回答认不出")
        except (httpx.HTTPError, ValueError, NotConfigured) as e:
            why = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else f"{type(e).__name__}：{e}"[:300]
            log.warning("Screenpipe 那边还没删（删除记录 %d）：%s", r["erase_seq"], why)
            errors.append((_theirs(r["erase_seq"]), why))
            continue
        with conn.transaction():
            conn.execute("DELETE FROM screenpipe_ranges WHERE erase_seq = %s", (r["erase_seq"],))
        done[r["erase_seq"]] = said
    return done, errors


# ───────────── 收件时 ─────────────

def black_incoming(cur: Cursor, encoder: Encoder, recs: list[dict]) -> list[str]:
    """收进来的 MP4 段里有删掉的帧：这几帧换成黑帧，记录改成指向新文件、这几帧记上 erased；全都是删掉的帧：这条不收（从 recs 里拿掉）。
    传上来的原文件记进 erased_blobs，收完扫掉（sweep）。这一段列着的，和总账里它以前那几版列着的（_listing），哪几帧要换：
      · 彻底删了、没有别的版本，或者图删了；
      · 总账里没有记录（这一批里刚送来的算有）、落在哪个删过的窗里（和删的时候同一个判断：_unrecorded、Scope.holds），或者以前的版本里已经换黑了。
    另外，这一段的时间碰到按时间段删过的窗（Screenpipe 那边也删了的那种）：文件里有、payload 里没列的帧也换黑。
    那是 Screenpipe 压好这一段、搬运器还没搬的时候，delete-range 删掉了它们的行（文件留着），这些帧的画面就是删掉的。
    返回 erase_files 里这次的 key。"""
    videos = [r for r in recs if r["kind"] == VIDEO and not r["gone"]]
    if not videos:
        return []
    before: dict[tuple, list[dict]] = {}
    for r in cur.execute("SELECT r.source_id, r.ext_id, r.gone, r.payload FROM records r JOIN unnest(%s::text[], %s::text[]) v(s, x)"
                         " ON r.source_id = v.s AND r.ext_id = v.x WHERE r.kind = %s AND r.erased_by IS NULL ORDER BY r.t_captured, r.seq",
                         ([r["source"] for r in videos], [r["ext_id"] for r in videos], VIDEO)).fetchall():
        before.setdefault((r["source_id"], r["ext_id"]), []).append(r)
    listings = [_listing([r, *before.get((r["source"], r["ext_id"]), [])]) for r in videos]
    frames = [(r["source"], x[0]) for r, listing in zip(videos, listings) for x in listing]
    gone = {(r["s"], r["x"]) for r in cur.execute(
        "SELECT f.s, f.x FROM unnest(%s::text[], %s::text[]) f(s, x) WHERE EXISTS (SELECT 1 FROM records r"
        " WHERE r.source_id = f.s AND r.kind = %s AND r.ext_id = f.x AND (r.erased_by IS NOT NULL OR r.image_erased_by IS NOT NULL))"
        " AND NOT EXISTS (SELECT 1 FROM records r WHERE r.source_id = f.s AND r.kind = %s AND r.ext_id = f.x"
        " AND r.erased_by IS NULL AND r.image_erased_by IS NULL)",
        ([f[0] for f in frames], [f[1] for f in frames], FRAME, FRAME))}
    here = {(r["source"], r["ext_id"]) for r in recs if r["kind"] == FRAME}
    scopes = [Scope.from_row(r) for r in cur.execute("SELECT * FROM erase_scopes").fetchall()]
    lost = {(f["segment"], f["spot"]) for f in _unrecorded(
        cur, "SELECT * FROM unnest(%s::text[], %s::text[], %s::timestamptz[], %s::timestamptz[], %s::jsonb[]) s(source_id, ext_id, t_event, t_event_end, payload)",
        [[r["source"] for r in videos], [r["ext_id"] for r in videos], [r["t_event"] for r in videos], [r["t_event_end"] for r in videos],
         [Jsonb({"frames": list(listing.values())}) for listing in listings]])
        if f["key"] not in here and (f["erased"] or any(s.holds(f["key"][0], f["lo"], f["hi"]) for s in scopes))}
    files = [next(b for b in r["blobs"] if b["role"] == "original") for r in videos]
    unlisted = _unlisted(cur, encoder, videos, files)
    keys, todo = [], []
    for r, old, listing, extra in zip(videos, files, listings, unlisted):
        hit = {x for x in listing if (r["source"], x[0]) in gone or ((r["source"], r["ext_id"]), x) in lost}
        black = {x[1] for x in hit} | extra
        if not black:
            continue
        cur.execute("INSERT INTO erased_blobs (sha256) VALUES (%s) ON CONFLICT DO NOTHING", (old["sha256"],))
        r["payload"] = {**r["payload"], "frames": _blackened(r["payload"]["frames"], listing, hit)}
        if all(f.get("erased") for f in r["payload"]["frames"]):
            recs.remove(r)
            continue
        todo.append((r, old, black))
    for (r, old, _), e in zip(todo, encoder.take([(blob_key(old["sha256"]), black) for _, old, black in todo])):
        _register(cur, e, old["mime"])
        keys.append(_put_later(cur, e, None))
        r["blobs"] = [{**b, "sha256": e.sha} if b is old else b for b in r["blobs"]]
    return keys


def _unlisted(cur: Cursor, encoder: Encoder, videos: list[dict], files: list[dict]) -> list[set[int]]:
    """收进来的每一段（files 是它们的 MP4）：前后 MARGIN 以内有按时间段删过的窗（不限 App、来源不限或是屏幕，Screenpipe 那边也删了）的，
    文件里有、payload 里没列的帧（按解码顺序从 0 数）。没有这种窗的不数，是空的。"""
    near = [r["source"] == SCREEN and cur.execute(
        "SELECT 1 FROM erase_scopes WHERE (source IS NULL OR source = %s) AND app IS NULL AND NOT chat"
        " AND t_to > %s AND (t_from IS NULL OR t_from < %s) LIMIT 1",
        (SCREEN, r["t_event"] - MARGIN, (r["t_event_end"] or r["t_event"]) + MARGIN)).fetchone() is not None for r in videos]
    counts = iter(encoder.take([(blob_key(f["sha256"]), None) for f, yes in zip(files, near) if yes]))
    return [set(range(next(counts))) - {f["offset_index"] for f in r["payload"]["frames"]} if yes else set() for r, yes in zip(videos, near)]


def rerun(conn: Connection, store: BlobStore, recs: list[dict], max_bytes: int, encoder: Encoder) -> tuple[set[int], list[str]]:
    """收件时（同一个事务、拿着 LEDGER_LOCK，这一批已经写进总账）：这一批里有落在某次删除的窗里的，对那个窗再跑一遍同一个删除计划，
    只看这一批前后 MARGIN 以内。返回（这次删掉的是总账里的哪几版（seq）、erase_files 里这次的 key）。"""
    if not recs:
        return set(), []
    lo, hi = min(r["t_event"] for r in recs) - MARGIN, max(r["t_event"] for r in recs) + MARGIN
    screen = any(r["kind"].startswith("screen.") for r in recs)
    sources = {r["source"] for r in recs}
    gone: set[int] = set()
    keys: list[str] = []
    for row in conn.execute("SELECT * FROM erase_scopes WHERE t_to > %s AND (t_from IS NULL OR t_from < %s)"
                            " ORDER BY erase_seq", (lo, hi)).fetchall():
        s = Scope.from_row(row)
        if (s.source and s.source not in sources) or ((s.app is not None or s.chat) and not screen):
            continue
        s = replace(s, t_from=max(lo, s.t_from) if s.t_from else lo, t_to=min(hi, s.end), now=min(hi, s.end))
        if s.t_from >= s.end:
            continue
        _quiet(conn)
        p = plan(conn, s, store, encoder.broken)
        if p.empty:
            continue
        p.fresh = {r["seq"] for r in recs if r["new"]}
        p.links = {"runs": sorted({tuple(x) for x in row["links"].get("runs", []) + p.links.get("runs", [])})} \
            if row["chat"] else {}
        _, more = _write(conn, store, p, report(p), encoder, BY_INGEST, max_bytes)
        keys += more
        gone |= {r["seq"] for r in p.rows}
    return gone, keys


UNUSED = "NOT EXISTS (SELECT 1 FROM record_blobs rb WHERE rb.sha256 = b.sha256)"


def sweep(cur: Cursor, shas: list[str]) -> list[str]:
    """这一批引用到的文件里，删掉的（erased_blobs）：又正常用上的，从名单里去掉；又传回来、没有任何记录在用的，删掉。
    只看这一批的：别的采集端刚传上来、批次还没到的文件不碰（那种传上来以后一直没人用的，归 sweep_unused）。
    返回 erase_files 里这次的 key（提交以后删文件）。"""
    cur.execute("DELETE FROM erased_blobs e WHERE e.sha256 = ANY(%s)"
                " AND EXISTS (SELECT 1 FROM record_blobs rb WHERE rb.sha256 = e.sha256)", (shas,))
    return drop_files(cur, [r["sha256"] for r in cur.execute(
        f"SELECT b.sha256 FROM blobs b JOIN erased_blobs e ON e.sha256 = b.sha256 WHERE b.sha256 = ANY(%s) AND {UNUSED}", (shas,)).fetchall()])


def sweep_unused(conn: Connection) -> list[str]:
    """登记着、没有任何记录在用的文件：传上来过了一天（传完文件，那一批没来就断了；那几条被拒收、补删了）就删掉，不管是 8090 还是入口传来的；
    彻底删过、又传上来的（erased_blobs）一小时。发送端以后又送来用它的记录：收到 409，再传一遍就行。
    只看登记表，不扫文件夹：库和文件夹配错一次，照文件夹删会把整个文件库当成没登记的删光。
    先不拿锁挑，有才拿收件的锁、在锁里再看一眼。常驻的投影器每分钟看一次。返回 erase_files 里这次的 key。"""
    old = ("SELECT b.sha256 FROM blobs b WHERE b.created_at < now() - CASE WHEN EXISTS (SELECT 1 FROM erased_blobs e WHERE e.sha256 = b.sha256)"
           f" THEN interval '1 hour' ELSE interval '1 day' END AND {UNUSED}")
    with conn.transaction():
        found = [r["sha256"] for r in conn.execute(old)]
    if not found:
        return []
    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        return drop_files(cur, [r["sha256"] for r in cur.execute(old + " AND b.sha256 = ANY(%s)", (found,)).fetchall()])


def drop_unused(conn: Connection, store: BlobStore, shas: list[str]) -> None:
    """一批因为没被允许保留（authorization.py）、书签换过了（ingest.BookmarkChanged）而不收：它的文件里没有任何记录在用的，登记和文件现在就删。
    conn 是空着的连接。"""
    with conn.transaction():
        cur = conn.cursor()
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        keys = drop_files(cur, [r["sha256"] for r in cur.execute(
            f"SELECT b.sha256 FROM blobs b WHERE b.sha256 = ANY(%s) AND {UNUSED}", (shas,)).fetchall()])
    finish_files(conn, store, keys)


def check_files(conn: Connection, store: BlobStore) -> dict:
    """登记的和文件库里的对一遍，只看不改。返回少了几个：files 登记着、文件不在或大小不对的，batches 封存的批次里文件不在的
    （大小不比：删除改写过的比登记的小），first 是头 FIRST 个的 key。少了的文件再传一遍就补上（blobstore.keep）。
    几万个文件不拿锁看；看着不对的，再拿着收件的锁一个一个看一眼：这期间正好删掉的、补回来的不算。
    删除刚编出来、还等着放进去的 MP4 不算：它在 tmp/，没放成的记在 files_errors 里。"""
    def lost(key: str) -> bool:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            if key.startswith("inbox/"):
                return bool(conn.execute("SELECT 1 FROM batches WHERE object_key = %s", (key,)).fetchone()) and not store.has(key)
            # 先查登记再看文件：新 MP4 是放好了才记做完的（_publish，不拿这把锁），反过来会看成少了
            r = conn.execute("SELECT byte_size FROM blobs WHERE sha256 = %s AND NOT EXISTS (SELECT 1 FROM erase_files"
                             " WHERE key = %s AND frames IS NOT NULL AND done_at IS NULL)", (key.rsplit("/", 1)[1], key)).fetchone()
            return r is not None and store.size(key) != r["byte_size"]

    with conn.transaction():
        blobs = {blob_key(r["sha256"]): r["byte_size"] for r in conn.execute("SELECT sha256, byte_size FROM blobs ORDER BY sha256")}
        batches = [r["object_key"] for r in conn.execute("SELECT object_key FROM batches ORDER BY object_key")]
    files = [k for k, size in blobs.items() if store.size(k) != size and lost(k)]
    sealed = [k for k in batches if not store.has(k) and lost(k)]
    first = [*files, *sealed][:FIRST]
    if first:
        log.error("文件库里少了东西：登记着的文件 %d 个不在或大小不对，封存的批次 %d 个不在。头几个：%s",
                  len(files), len(sealed), "、".join(k.rsplit("/", 1)[1][:12] for k in first))
    return {"files": len(files), "batches": len(sealed), "first": first}


# ───────────── 提交以后的文件 ─────────────

class Unusable(Exception):
    """新编出来的 MP4 的临时文件用不了（不见了、空的、坏了）。"""


class NeverSeen(Exception):
    """要删、要改写的文件不在文件库里，也不是上次删到一半：拿着的多半是另一个目录。不记做完。"""

    def __init__(self, store: BlobStore):
        super().__init__(f"文件库 {store.root} 里没有这个文件，以前也没见过它：看看 LOCAL_HELPER_BLOB_DIR 是不是写错了")


def finish_files(conn: Connection, store: BlobStore, keys: list[str] | None = None) -> list[tuple[str, str]]:
    """删除提交以后要动的文件（erase_files 里还没做的；keys 给了只做这几个）。先放新的（_put），再改写、删旧的（_strip、_drop）。
    一个文件一个事务，做完才记做完：断在哪一步，那一行都还在，下次重做；做到一半又来一次删除要改同一个文件的，等它提交再重新打开（_later）。
    conn 是调用方空着的连接。一项出错：记下来接着做别的，下次再试。返回出错的 [(key, 原因)]。"""
    if keys is not None and not keys:
        return []
    errors: list[tuple[str, str]] = []
    conn.autocommit = True           # 每一件自己开、自己提交事务；锁外面的查询不留着事务

    def step(key: str, work: Callable[[Connection, BlobStore, str], None]) -> None:
        try:
            work(conn, store, key)
        except Exception as e:  # noqa: BLE001 —— 一个文件坏了不挡别的：记下来，下次再试
            why = str(e) if isinstance(e, (NeverSeen, OSError, Unusable)) else where(e)     # 别的错里可能抄着记录里的字
            log.warning("删除留下的文件 %s 没做成：%s", key, why)
            errors.append((key, why))

    def _begin(conn: Connection, store: BlobStore, key: str) -> None:
        if store.has(key):           # 看见过它，才动手：断在半路，下次不在了也认得是上次删到一半（NeverSeen）
            conn.execute("UPDATE erase_files SET dropping_at = now() WHERE key = %s AND done_at IS NULL AND dropping_at IS NULL", (key,))
        (_strip if key.startswith("inbox/") else _drop)(conn, store, key)

    def _clean_all(conn: Connection, store: BlobStore, key: str) -> None:
        for f in Path(store.tmp_dir()).iterdir():
            step(f"tmp/{f.name}", _clean_tmp)

    def todo(publish: bool) -> list[str]:   # 要删的里面，用不着了的新 MP4（from_key 有值）先删：它们删了，原文件才能删
        return [r["key"] for r in conn.execute(
            "SELECT key FROM erase_files WHERE done_at IS NULL AND frames IS " + ("NOT NULL" if publish else "NULL")
            + (" AND key = ANY(%s)" if keys is not None else "")
            + " AND coalesce(after_seq, 0) <= coalesce((SELECT cursor_seq FROM projections WHERE name = 'screen_video'), 0)"
            " ORDER BY from_key IS NULL, key", [keys] if keys is not None else [])]
    try:
        for key in todo(True):
            step(key, _put)
        for key in todo(False):
            step(key, _begin)
        if keys is None:
            step("tmp/", _clean_all)
    finally:
        conn.autocommit = False
    return errors


def _still_open(errand_id: str) -> bool:
    """Only the PID suffix of the host protocol can keep a cleanup job open.

    No command line or process name is read. Reuse of a PID can delay retirement
    of the tombstone, but never prevents the immediate removal of the folder.
    """
    parts = errand_id.split("-")
    if (len(parts) != 5 or [len(p) for p in parts[:4]] != [4, 2, 2, 6]
            or not all(p.isascii() and p.isdecimal() for p in parts) or len(parts[-1]) > 10):
        return False
    pid = int(parts[-1])
    if not 0 < pid < 2**31:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def drop_errands(conn: Connection, folder: Path) -> tuple[list[str], list[tuple[str, str]]]:
    """删掉的办的事（errand_folders）：它在 folder（data/errand）里的文件夹整个删掉，删完才去掉那一行；断在中间的下次接着删。
    窗口还开着的，马上删，那一行留着，关了以后再删一遍才去掉：宿主可能重建临时文件（如粘贴的图）。
    conn 是调用方空着的连接。返回（删了的文件夹，出错的 [(哪一个, 原因)]）。"""
    with conn.transaction():
        ids = [r["errand_id"] for r in conn.execute("SELECT errand_id FROM errand_folders ORDER BY 1")]
    gone, errors = [], []
    for x in ids:
        try:
            with conn.transaction():
                if not conn.execute("SELECT 1 FROM errand_folders WHERE errand_id = %s FOR UPDATE", (x,)).fetchone():      # 别的进程刚做完
                    continue
                closed = not _still_open(x)                     # 先看再删：看完才关的，留给下一次
                if (folder / x).exists():
                    shutil.rmtree(folder / x)
                    gone.append(str(folder / x))
                if closed:
                    conn.execute("DELETE FROM errand_folders WHERE errand_id = %s", (x,))
        except OSError as e:
            log.warning("办的事 %s 的文件夹没删成：%s", x, type(e).__name__)
            errors.append((f"办的事 {x} 的文件夹", f"{type(e).__name__}: {e}"[:500]))
    return gone, errors


def _claim(conn: Connection, key: str) -> dict | None:
    """这一件归这个事务做：锁住那一行，重新读。已经做完了（别的进程做的）：None。
    锁着的时候，别的删除改不了这一行（_later 等着），之后读到的墓碑、总账都是已经提交的；它提交以后再打开这一行，会重做一遍。"""
    return conn.execute("SELECT * FROM erase_files WHERE key = %s AND done_at IS NULL FOR UPDATE", (key,)).fetchone()


def _done(conn: Connection, key: str) -> None:
    conn.execute("UPDATE erase_files SET done_at = now() WHERE key = %s", (key,))


def _put(conn: Connection, store: BlobStore, key: str) -> None:
    """新编出来的 MP4 从 tmp/ 放进文件库（_publish）。临时文件用不了：从原文件再编一份（_redo），放那一份。"""
    try:
        _publish(conn, store, key)
    except Unusable as e:
        log.warning("新编出来的 MP4 %s 用不了（%s）：从原文件再编一份", key, e)
        if new := _redo(conn, store, key):
            _publish(conn, store, new)


def _drop(conn: Connection, store: BlobStore, key: str) -> None:
    """删一个文件（tmp 有值的连临时文件一起）。又有记录正常引用的（登记着）不删，只记做完。
    换下来的旧 MP4 要等两样：投影器 screen_video 跟过 after_seq（finish_files 挑的时候看），从它编的新 MP4 都确实放进了文件库、
    或者用不着了：同一段里没删的帧，任何时候都有一个文件能读出来（新的放进去以前读原文件，video.source）。
    拿着收件的锁查、删：放文件进来并登记的（blobstore.keep）、从它编新 MP4 的（_write、_redo）都拿着这把锁。"""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        r = _claim(conn, key)
        if r is None or r["frames"] is not None:
            return
        at = conn.execute("SELECT cursor_seq FROM projections WHERE name = 'screen_video'").fetchone()
        if r["after_seq"] and (at is None or at["cursor_seq"] < r["after_seq"]):
            return
        if conn.execute("SELECT 1 FROM erase_files WHERE from_key = %s AND done_at IS NULL", (key,)).fetchone():
            return
        # 没放进去过的新 MP4（tmp 有值）：临时文件在哪个文件库的 tmp/ 里，它就只可能在那个文件库里
        if not store.has(key) and r["dropping_at"] is None and not (r["tmp"] and Path(r["tmp"]).parent == Path(store.tmp_dir())):
            raise NeverSeen(store)
        if not conn.execute("SELECT 1 FROM blobs WHERE sha256 = %s", (key.rsplit("/", 1)[1],)).fetchone():
            store.delete(key)
        if r["tmp"]:
            Path(r["tmp"]).unlink(missing_ok=True)
        _done(conn, key)


def _clean_tmp(conn: Connection, store: BlobStore, key: str) -> None:
    """tmp/ 里的一个文件，放了 TMP_AGE 还没人认领：进程中途没了留下的，里面可能是删掉的东西，删掉。文件库里正式的位置上也有这个文件、
    库里却没有登记、也没有等着删的：放进去以后没登记成（blobstore.keep），那一份一起删，先删它、后删 tmp/ 里的。拿着收件的锁看：
    正在放的这时都登记完了。等着放进去的新 MP4 不动；封存批次的标记归 ingest.clean_pending，手机传到一半的归 secretary/uploads.gc。
    程序只往 tmp/ 里写普通文件，别的（文件夹、链接）不是它留下的，不动。"""
    f = store.root / key
    try:
        st = f.lstat()
        if (f.name.startswith((ingest.PENDING, uploads.PART)) or not stat.S_ISREG(st.st_mode) or time.time() - st.st_mtime < TMP_AGE.total_seconds()
                or conn.execute("SELECT 1 FROM erase_files WHERE tmp = %s AND done_at IS NULL", (str(f),)).fetchone()):
            return
        with open(f, "rb") as b:
            sha = hashlib.file_digest(b, "sha256").hexdigest()
    except FileNotFoundError:        # 正好放进了文件库
        return
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
        if not conn.execute("SELECT 1 FROM blobs WHERE sha256 = %s UNION ALL SELECT 1 FROM erase_files WHERE key = %s AND done_at IS NULL",
                            (sha, blob_key(sha))).fetchone():
            store.delete(blob_key(sha))
        f.unlink(missing_ok=True)


def _publish(conn: Connection, store: BlobStore, key: str) -> None:
    """新编出来的 MP4（erase_files 的一行）放进文件库，记做完。等着的时候又成了要删的（_later 把 frames 清空了）：不放，归 _drop。
    放之前核对：字节的指纹就是记下的、帧数和原文件一样，不对抛 Unusable。已经没有记录用它就不放了，删掉临时文件。"""
    sha = key.rsplit("/", 1)[1]
    with conn.transaction():
        r = _claim(conn, key)
        if r is None or r["frames"] is None:
            return
        tmp = r["tmp"]
        if not conn.execute("SELECT 1 FROM record_blobs WHERE sha256 = %s LIMIT 1", (sha,)).fetchone():
            Path(tmp).unlink(missing_ok=True)
        elif os.path.exists(tmp):
            data = Path(tmp).read_bytes()
            if sha256_hex(data) != sha:
                raise Unusable(f"临时文件 {tmp} 的指纹和记下的不一样（空的或坏了）")
            if (n := video.count(data)) != r["frames"]:
                raise Unusable(f"临时文件 {tmp} 解出 {n} 帧，原文件有 {r['frames']} 帧")
            store.put_file(key, tmp)
        elif not store.has(key):         # 在的话：上次放进去了，没来得及记做完
            raise Unusable(f"临时文件不见了：{tmp}")
        _done(conn, key)


def _using(cur: Connection | Cursor, sha: str) -> dict | None:
    """用着这个 MP4 的那一段的当前版本（没删的）；它已经不是当前版本了：None。"""
    return cur.execute(
        "SELECT r.*, b.mime, b.name FROM record_blobs b JOIN records r ON r.seq = b.record_seq"
        " WHERE b.sha256 = %s AND r.kind = %s AND r.erased_by IS NULL AND NOT EXISTS (SELECT 1 FROM records n"
        " WHERE n.source_id = r.source_id AND n.kind = r.kind AND n.ext_id = r.ext_id AND n.erased_by IS NULL"
        " AND (n.t_captured, n.seq) > (r.t_captured, r.seq))", (sha, VIDEO)).fetchone()


def _redo(conn: Connection, store: BlobStore, key: str) -> str | None:
    """新编出来的 MP4 用不了：从原文件（from_key：等新的放进去才删，所以还在）把同样几帧换黑再编一份。出来的一模一样：这一行换上这一份。
    不一样（系统的编码器换过版本）：这一段写一个新版本指向它，用不了的那个从文件表去掉，那一行改成要删（_later 那样，tmp、from_key 留着）：
    投影器跟过新版本以前，读图还从原文件读。用它的已经不是这一段的当前版本了：不写新版本，只改成要删。
    返回等着放进文件库的那一行的 key，或 None。
    编码慢，在拿锁以前做；拿了锁再看：那一行、那一段都没变才写，变了这一份丢掉，没做完的下次再来。"""
    sha = key.rsplit("/", 1)[1]
    made: list[str] = []
    new = None
    r = conn.execute("SELECT * FROM erase_files WHERE key = %s AND done_at IS NULL AND frames IS NOT NULL", (key,)).fetchone()
    if r is None:
        return None
    try:
        was = _using(conn, sha)
        e = _encode(store, r["from_key"], set(r["black"]), made)
        with conn.transaction():
            cur = conn.cursor()
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,))
            h = _using(cur, sha)
            if _claim(conn, key) != r or (h and h["seq"]) != (was and was["seq"]):
                return None
            if e.sha == sha:
                new = _put_later(cur, e, r["erase_seq"])
            else:
                seq = None
                if h:
                    _register(cur, e, h["mime"])
                    new = _put_later(cur, e, r["erase_seq"])
                    (seq,) = ingest.append_records(conn, store, DEVICE, [_version(
                        h, h["payload"]["frames"], e.sha, h["mime"], h["name"], _ms(datetime.now(timezone.utc)))], MAX_BYTES)
                    cur.execute("DELETE FROM record_blobs WHERE sha256 = %s", (sha,))
                    cur.execute("DELETE FROM blobs WHERE sha256 = %s", (sha,))
                cur.execute("UPDATE erase_files SET frames = NULL, after_seq = %s WHERE key = %s", (seq, key))
        if new:
            made = []                    # 提交了：编好的这一份记在 erase_files 里等着放
        return new
    finally:
        for m in made:
            Path(m).unlink(missing_ok=True)


def _strip(conn: Connection, store: BlobStore, key: str) -> None:
    """封存的一批：去掉删掉的记录的行（按身份删的，和窗里删掉的那几版：同一身份、同一个 t_event），按行原样筛，不再校验别的。
    读文件、查墓碑、换上去、记做完都在锁着这一行的一个事务里（_claim）：别的删除不会夹在中间，也不会被这一份旧的盖掉。
    收下了的批次（batches）封存的文件只改写、不删，不在就是没见过。"""
    with conn.transaction():
        if _claim(conn, key) is None:
            return
        if not store.has(key):
            raise NeverSeen(store)
        raw = store.get_bytes(key)
        if (kept := _without_erased(conn, raw)) != raw:
            store.put_bytes(key, kept)
        _done(conn, key)


def _without_erased(conn: Connection, raw: bytes) -> bytes:
    ids = {identity(r) for _, r in ingest.batch_lines(raw)[1] if r}
    if not ids:
        return raw
    s, k, x = (list(v) for v in zip(*ids))
    banned = _ids(conn.execute("SELECT source_id, kind, ext_id FROM tombstones WHERE (source_id, kind, ext_id) IN"
                               " (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))", (s, k, x)))
    erased = {((r["source_id"], r["kind"], r["ext_id"]), r["t_event"]) for r in conn.execute(
        "SELECT source_id, kind, ext_id, t_event FROM records WHERE erased_by IS NOT NULL AND (source_id, kind, ext_id) IN"
        " (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))", (s, k, x))}

    def drop(r: dict) -> bool:
        return identity(r) in banned or (identity(r), r["t_event"]) in erased

    return ingest.strip_batch(raw, drop) if any(drop(r) for _, r in ingest.batch_lines(raw)[1] if r) else raw


def clear_titles(conn: Connection) -> int:
    """屏幕上的对话的标题只留到窗里的都搬来了：晚到的帧、解析、条目要靠它认。搬运器一张表一张表各搬各的，搬不成的一行先记着、以后再试，
    所以要靠标题认的三张表（BY_TITLE），每一张都要：
      · 书签的 late 里没有它：书签以前的每一行都有着落，也没有停住（collectors/drain.py）；
      · 书签过了窗尾：晚于窗尾 5 分钟的已经有一条进了总账，它在 Screenpipe 那边的编号不超过书签。从头再搬的时候书签退回去了，
        以前送来的那条不算，窗里的又要来一遍。
    没有书签、书签里没有这张表的：不清。之后再送来的，靠以前认出的解析和“同一条再送”认，用不着标题。返回清了几个。"""
    arrived = " AND ".join(
        "EXISTS (SELECT 1 FROM records r WHERE r.source_id = c.source_id AND r.kind = ANY(%s) AND r.t_event > s.t_to + %s"
        " AND jsonb_typeof(r.payload->%s) = 'number' AND r.payload->%s <= c.cursor->%s)" for _ in BY_TITLE)
    with conn.transaction():
        return conn.execute(
            "UPDATE erase_scopes s SET title = NULL FROM sources c WHERE s.title IS NOT NULL AND c.source_id = %s"
            f" AND NOT coalesce(c.cursor->'late', '{{}}') ?| %s AND {arrived}",
            [SCREEN, [key for key, *_ in BY_TITLE],
             *(x for key, kinds, number in BY_TITLE for x in (kinds, timedelta(minutes=5), number, number, key))]).rowcount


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

_RULE = re.compile(r"\A[-*+]\s++(?P<app>\S.*?)(?<!\s)\s*+[：:]\s*+过\s*+(?P<days>\d++)\s*+天删图")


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
    去掉传上来一直没有记录用的文件（sweep_unused），做完删除提交以后没做完的文件（finish_files）、没写的日记（summary.write_diaries）、
    没删的办的事的文件夹（drop_errands），删掉没提交的批次留下的封存文件（ingest.clean_pending），清掉用不着的对话标题，
    叫 Screenpipe 删它那边还没删的（drop_ranges；它可能很久才回，放在最后）；登记的和文件库里的对一遍（check_files，每天一次）；
    到了时间照删除规则只删图（每天一次）。这几样各做各的，一样出错记进 files_errors，不挡别的（each）；数据库断了整个停，下一分钟再来。
    状态（projections.state）：ran_at 上次照规则跑的时间、next_at 下次、rules 几条、erase_seq 和 frames 删除记录的编号和
    删了几帧的图；rules_error 照规则跑出的错（出错一小时以后再试）；files_errors 没做成的文件、日记、Screenpipe 那边（下一分钟再试）；
    files_check 上次核对的时刻（at）和少了的（check_files 返回的）。"""

    def __init__(self, pool: ConnectionPool, ctx: Ctx, projector: Projector,
                 clock: Callable[[], datetime] | None = None):
        self.pool, self.ctx, self.p = pool, ctx, projector
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def step(self) -> float:
        now, ctx = self.clock(), self.ctx
        errors: list[tuple[str, str]] = []
        with self.pool.connection() as conn:
            for what, work in (("去掉没有记录用的文件", lambda: sweep_unused(conn) and []),
                               ("删除留下的文件", lambda: finish_files(conn, ctx.blobs)),
                               ("重写日记", lambda: summary.write_diaries(conn, ctx.diary)),
                               ("办的事的文件夹", lambda: drop_errands(conn, ctx.errands)[1]),
                               ("没提交的批次留下的封存文件", lambda: ingest.clean_pending(conn, ctx.blobs) and []),
                               ("清对话标题", lambda: clear_titles(conn) and []),
                               ("叫 Screenpipe 删", lambda: drop_ranges(conn, ctx.screenpipe)[1])):
                errors += each(conn, errors, what, work) or []
            with conn.transaction():
                state = load_state(conn, self.p.name)
            if not (last := state.get("files_check")) or now - datetime.fromisoformat(last["at"]) >= DAILY:
                if found := each(conn, errors, "核对文件库", lambda: check_files(conn, ctx.blobs)):
                    state["files_check"] = {"at": now.isoformat(), **found}
                    save_state(conn, self.p, state)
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
            why = str(e) if isinstance(e, (RulesError, Undone)) else where(e)
            log.error("照删除规则只删图出错，一小时以后再试：%s", where(e))
            state.update(next_at=(now + RETRY).isoformat(), rules_error=why,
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

    def progress(self, conn: Connection) -> dict:
        return {"pending": _pending(conn)}

    def worker(self, pool: ConnectionPool, ctx: Ctx) -> Callable[[], float] | None:
        return RulesJob(pool, ctx, self).step if ctx.erase_rules is not None else None


# ───────────── 命令行 ─────────────

def local_time(v: str, z: tzinfo | None = None) -> datetime:
    """命令行里的时间：ISO 写法，不写时区按 z（不给是这台 Mac 的）的本地时间。换夏令时的那一夜，有两个的、跳过去没有的钟点不猜，报错叫他写明。"""
    t = datetime.fromisoformat(v)
    if t.tzinfo:
        return t
    a, b = (t.replace(tzinfo=z, fold=f).astimezone(timezone.utc) for f in (0, 1))
    if a != b:
        which = [t.replace(tzinfo=timezone(t - x.replace(tzinfo=None))).isoformat() for x in (a, b)]
        raise ValueError(f"{v}：那天夜里换夏令时，这个钟点有两个，或者跳过去了没有。写明是哪一个：{which[0]} 或 {which[1]}")
    return a.astimezone(z)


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
        out.append(f"范围：秘书记住的一条 {sc['memory']}（所有版本、你改它的记录、记下它和引着它那一句的决定记录，以后再送来拒收；"
                   "它换掉过的那条回到以前的样子）")
        if rep["linked"]:
            out.append(f"和它是一条的（挪到另一个文件的）一起删：{'、'.join(rep['linked'])}")
        if rep["turned"]:
            out.append(f"你把别的一条改成过这一句的：{'、'.join(rep['turned'])}，只删改成它的那几版（和接着它改的），说别的事的那几版留着："
                       "现在写着这一句的，回到改以前的样子")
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
        if chats := rep["chats"]:
            out.append(f"你和秘书的对话不按时间段删：这段时间里说过话的 {len(chats)} 个留着（"
                       + "、".join(f"{x['conversation_id']} 最后一句在 {datetime.fromisoformat(x['last']).astimezone():%Y-%m-%d %H:%M}" for x in chats)
                       + "），里面的提醒照常响。要删：local-helper erase conversation --id 编号（整个对话）")
    if rep.get("learned"):
        out.append(f"从这段对话里的改动学来的习惯 {len(rep['learned'])} 条（{'、'.join(rep['learned'])}），不跟着删；"
                   "要删：local-helper erase memory 编号")
    recs = rep["records"]
    out.append(f"总账：清空 {sum(recs.values())} 条记录（{rep['rows']} 行），内容 {_mb(rep['ledger_bytes'])}"
               + ("：" + "、".join(f"{k} {n}" for k, n in recs.items()) if recs else ""))
    v = rep["videos"]
    out.append(f"图：{rep['frames']} 帧（MP4 里换成黑帧 {v['frames_blacked']} 帧：重新编码 {v['reencoded']} 段、"
               f"整段删 {v['erased']} 段；帧自带的图 {rep['images']} 张）")
    if v["broken"]:
        out.append(f"坏了、解不开的 MP4 {v['broken']} 段：换不了黑，整段删，里面别的帧的图也跟着没了（别的帧的字还在）")
    if any(rep["unrecorded"].values()):
        lost = {"frames": "MP4 段里列着的 {} 帧", ELEMENTS: "界面元素 {} 份", UI_EVENT: "界面事件 {} 个"}
        out.append("总账里没有记录的帧（一直没搬成，或者还没搬到；认不出是哪个 App、哪个对话的）算在里面一起删："
                   + "、".join(lost[k].format(n) for k, n in rep["unrecorded"].items() if n))
    out.append(f"文件库：删 {rep['files']['count']} 个文件，共 {_mb(rep['files']['bytes'])}；改写封存的批次 {rep['batches']} 个")
    if rep["mode"] == "erase":
        s = rep["summaries"]
        out.append(f"投影：{rep['segments']} 个屏幕片段重切，{rep['descriptions']} 条看图描述重写；"
                   f"受影响的总结：小时 {s.get('hour', 0)} 条、天 {s.get('day', 0)} 条（删除时当场删掉，日记跟着改；后台按剩下的资料重写）")
        out.append(f"口述备忘的文字：{rep['transcripts']} 条（删除时当场删掉）")
        out.append(f"扫名字的字：{rep['names']} 条（删除时当场删掉，别的记录里没有的行连同列出的名字一起删）")
        if rep["errands"] and "errand" not in sc:
            out.append(f"办的事：碰到 {rep['errands']} 件，整件一起删（清单、依据里互相抄着填的值和你说的话）")
        if (n := rep["lines"])["erased"]:
            out.append(f"检查清单上的：{n['erased']} 行，连同看它们的留底、照着它们说的话一起删"
                       + (f"。其中 {n['listed']} 行还写在 检查清单.md 里：文件不动，最多一分钟又会记下来，要删就先从文件里去掉" if n["listed"] else ""))
        m = rep["memory"]
        if m["gone"] or m["kept"]:
            out.append(f"记住的事：{m['gone']} 条跟着删掉（删完重写 关于我.md、我的习惯.md）")
        if m["kept"]:
            out.append(f"记住的事 {m['kept']} 条（{'、'.join(rep['memory_kept'])}）只删从这里来的版本，别的版本（你亲手改过的、在别处说的）留着；"
                       "要删：local-helper erase memory 编号")
        if rep["reworded"]:
            out.append(f"从删掉的那里挪到另一个文件、你亲手改过字的 {len(rep['reworded'])} 条（{'、'.join(rep['reworded'])}），不跟着删（它是你写的）；"
                       "要删：local-helper erase memory 编号")
        for x in rep["cited"]:
            what = "这一条" if "memory" in sc else "要删的内容"
            out.append(f"办的那件事 {x['errand']} 里" + (f"引着{what}（不跟着删）：{'、'.join(x['at'])}；" if x["at"] else f"查到过{what}（不跟着删），它说的话里可能抄着；")
                       + f"要连那件事一起删：local-helper erase errand {x['errand']}")
        if rep["again"]:
            at = [f"对话 {x['conversation_id']} 第 {x['turn']} 轮" if x["turn"] else "一条口述备忘里" for x in rep["again"]]
            out.append(f"从这里建的提醒有 {len(at)} 条留着，照常响：你在别处又要过一遍（{'、'.join(at)}），改成是那一次要的")
        t, kept = rep["turns"], rep["scrubbed"]
        if kept:
            which = "记下、换掉、撤销、带着这一条，或者问为什么时依据里引着它的问答" if "memory" in sc else "改过、问过从这里建的提醒，换掉、带着从这里记下的事，或者问为什么时依据里引着这里的问答"
            out.append(f"{which}：留着 {len(kept)} 轮（{'、'.join(kept)}），本机写进备注、依据、发出去的全文里的那几行擦掉，以后不再当历史发给云端；"
                       "你说的话、改写过的问题（发出去的那条里也有）、回答不动，里面要是提到了它也不擦，要连它们一起删：" + ("加 --turns" if "turns" in sc else "删那个对话"))
        if "memory" not in sc:
            out.append(f"引用过这段内容的问答：{t['referencing']} 轮，因此一并删的后面几轮 {t['later']} 轮；"
                       f"引用过的看清单 {t['checks']} 次" + ("（一并删掉）" if t["erased"] else
                                                     ("（没动，以后不再当历史发给云端；加 --turns 一并删掉）" if t["referencing"] or t["checks"] else "")))
    sp = rep["screenpipe"]
    if sp.get("error"):
        out.append(f"Screenpipe：那边还没删（{sp['start']} 到 {sp['end']}）：{sp['error']}。常驻的投影器每分钟再叫它删，直到删掉")
    elif sp["action"] == "delete-range":
        out.append(f"Screenpipe：{'删了' if done else '会删'} {sp['start']} 到 {sp['end']} 的记录和本机的 MP4、截图"
                   "（跨过边界的 MP4 段它留着，最多 7 天）"
                   + (f"：{json.dumps(sp['result'], ensure_ascii=False)}" if sp.get("result") else ""))
    else:
        out.append(f"Screenpipe：{sp['note']}")
    if rep.get("folders"):
        out.append(f"办事的文件夹 {'、'.join(rep['folders'])} {'也删了' if done else '一起删'}")
    elif "errand" in sc and not rep["rows"] and not done:
        out.append("没有这件事：总账里没有（没有过，或者删过了），文件夹也没有。看看编号对不对")
    if done and (left := _left(rep["pending"])):
        out.append(f"还没做完：{left}。常驻的投影器接着做（每分钟看一次），做完以前不算删干净；还剩几样看 local-helper status 的 erase_rules")
    if done:
        out += [f"没做成：{key}：{why}" for key, why in rep["errors"]]
    out.append("删不掉：已经发给云端的（云端按它自己的规则留）")
    return "\n".join(out)


def _left(pending: dict) -> str:
    names = {"batches": "封存的批次 {} 个没改写", "videos": "换过黑帧的 MP4 {} 个没放进文件库", "files": "文件 {} 个没删",
             "diary_days": "日记 {} 天没重写", "errand_folders": "办的事的文件夹 {} 个没删干净（窗口还开着的，关了才算）",
             "screenpipe": "Screenpipe 那边 {} 段没删"}
    return "、".join(names[k].format(n) for k, n in pending.items() if n)


def cli(args, s: Settings, pool: ConnectionPool) -> dict:
    """local-helper erase …（cli.py 解析好参数）。返回 report()，真删的另有 errors：有没做成的，命令的退出码不是 0。参数写错：SystemExit。"""
    try:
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
        scope.check()
    except ValueError as e:
        raise SystemExit(f"local-helper erase：{e}") from None
    store = BlobStore(s.blob_dir)
    if not args.execute:
        with pool.connection() as conn:
            p = plan(conn, scope, store)
        return {**report(p), "folders": [str(x) for i in p.errands if (x := Path(s.errand_dir) / i).exists()]}
    by = f"{'删除规则，' if args.what == 'rules' else ''}命令行（{getpass.getuser()}）"
    try:
        return execute(pool, store, scope, by=by, screenpipe=screenpipe_client(s), max_bytes=s.max_batch_bytes, diary=Path(s.diary_dir),
                       errands=Path(s.errand_dir), memory_files=memory.Files(pool, store, s.max_batch_bytes, Path(s.about_me), Path(s.habits)))
    except Undone as e:
        raise SystemExit(f"local-helper erase：{e}") from None
