"""检查清单（docs/检查清单.md，用户用 Obsidian 改，不进 git）：上面现在有哪几行，每一行写没写着别往外说。看不看、说不说在 heartbeat.py。

清单上的一行和他在别处打的字一样，写下就算，不等到该看它：
  read()    读一遍。没见过的一行，词认得出的当场停授权，别的先记下还没认（consent.on_list）
  unread()  往外发以前读一遍：每一轮开头、重答以前、./do 问 Gemini 以前，和 memory.unread 一起。返回没读成的
  hear()    后台读一遍（入口的 errands 循环，最多隔 60 秒），还没认的一行一行问本机模型（consent.line）
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import timedelta
from difflib import SequenceMatcher
from pathlib import Path

from psycopg import Connection

from .. import handfile
from ..errors import where
from . import AUDIT_CHECK, SERVER, SOURCE, consent, looked, when
from .memory import Files

log = logging.getLogger("local_helper.secretary")

LIKE = 0.8             # 清单里新出现的一行，短的那一句里和一行刚不在了的一样的字超过这么多，就是改了几个字的那一行

TEMPLATE = """# 检查清单

秘书在允许的时段里（默认 9–21 点）每 30 分钟看一遍这里。到了该看的条目，就从你的记录里查一次；有值得告诉你的才在“秘书”对话里说，没有就不出声，说过的不重复说。和推断的跟进合起来，每天最多说 3 次。

写法：在下面「## 清单」里一行一条：`- 多久看一次：要看什么`。多久看一次写：每 30 分钟、每小时、每 2 小时、每天、每 3 天、每周。
整行用 `%%` 包起来的不算（Obsidian 里也看不见）：下面两条例子就是这样关掉的，去掉两头的 `%%` 就生效。
「## 清单」里只能写这几种行和空行；写错了，秘书会在“秘书”对话里告诉你第几行不对，整份清单那一次都不看。

## 清单

%% - 每 2 小时：有没有新的快递取件码 %%
%% - 每天：有没有要我回复、我还没回的邮件 %%
"""

_ABOVE = {x.strip() for x in TEMPLATE.split("\n## ")[0].splitlines()}      # 「## 清单」上面写着的几行。他手上那一份是照这几行建的：改了这几行，那一份就算写错了
_ITEM = re.compile(r"[-*+]\s+每\s*(?:(\d+)\s*)?(分钟|小时|天|周)\s*[：:]\s*(\S.*)")
_UNIT = {"分钟": timedelta(minutes=1), "小时": timedelta(hours=1), "天": timedelta(days=1), "周": timedelta(weeks=1)}


class ChecklistError(ValueError):
    """检查清单里有认不出的行，或者写错了地方的行：第 line 行。这句话里可能抄着他写的字，记到删不掉的地方只写第几行。"""

    def __init__(self, line: int, why: str):
        super().__init__(f"第 {line} 行{why}")
        self.line = line


@dataclass
class Item:
    id: str              # 这一条的编号：要看什么（规范化后）的 SHA-256 前 16 位；改了频率还是同一条
    what: str
    every: timedelta
    every_said: str      # 原话里的“每 2 小时”


def load(path: Path) -> list[Item]:
    """清单上现在的几行。没有这个文件：一行都没有。认不出的行、写在「## 清单」上面的抛 ChecklistError，不是文字的抛 handfile.Unreadable。"""
    try:
        text = handfile.read(path)
    except FileNotFoundError:
        return []
    items, inside = [], False
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s.startswith("## "):
            inside = True
            continue
        if not s or (len(s) >= 4 and s.startswith("%%") and s.endswith("%%")):
            continue
        if not inside:
            if s not in _ABOVE:
                raise ChecklistError(n, "写在「## 清单」上面，我不看，要看的写到下面去")
            continue
        m = _ITEM.fullmatch(s)
        if not m:
            raise ChecklistError(n, f"「{s[:20]}」看不懂，要写成「- 每 2 小时：要看什么」")
        every = _UNIT[m[2]] * int(m[1] or 1)
        if every < timedelta(minutes=30):
            raise ChecklistError(n, f"「{s[:20]}」太勤了，最短每 30 分钟看一次")
        what = m[3].strip()
        items.append(Item(hashlib.sha256(when.flat(what).encode()).hexdigest()[:16], what, every,
                          f"每 {m[1]} {m[2]}" if m[1] else f"每{m[2]}"))
    return items


def _likeness(a: str, b: str) -> float:
    """两行说的有多像：短的那一句里，几成的字照着次序也在另一句里。标点、空白不算。"""
    a, b = (re.sub(r"[\W_]+", "", when.flat(x)) for x in (a, b))
    same = sum(m.size for m in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())
    return same / max(1, min(len(a), len(b)))


def line_ids(conn: Connection, item: Item, items: list[Item]) -> list[str]:
    """这一行的编号，和它改字以前的编号（看到哪儿了、给过什么、没放下什么都接着用）。items：清单现在的几行。
    编号是照字算的，改一个字就换一个。它最近一次看过以后（没看过的不论），有一行看过、现在不在清单里了、又像它（LIKE）的，就是它改以前的；
    h 开头的是记着的习惯（heartbeat.watched），不是清单上的。只往回认到清单最近一次有人看以前 looked.BACK（隔得更久才看一次的，那么久）。一行只接一次：后来已经有别的行接着看的不算。"""
    rows = conn.execute("SELECT DISTINCT ON (payload->>'item_id') payload->>'item_id' AS id, payload->>'item' AS what, payload->'was' AS was, t_event AS t, seq,"
                        " max(t_event) OVER () AS latest FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
                        " AND payload->>'error' IS NULL ORDER BY payload->>'item_id', t_event DESC, seq DESC", (SOURCE, AUDIT_CHECK, SERVER)).fetchall()
    here, at = {i.id for i in items} | {r["id"] for r in rows if r["id"][0] == "h"}, {r["id"]: (r["t"], r["seq"]) for r in rows}
    mine = next((r for r in rows if r["id"] == item.id), None)
    taken = {i for r in rows for i in r["was"] or [] if at.get(i, at[r["id"]]) < at[r["id"]]}
    gone = [(_likeness(r["what"], item.what), *at[r["id"]], r) for r in rows
            if r["id"] not in here | taken and (mine is None or at[r["id"]] > at[item.id]) and r["t"] >= r["latest"] - max(looked.BACK, item.every)]
    like, *_, old = max((x for x in gone if x[0] > LIKE), default=(0, None))
    return list(dict.fromkeys([item.id, *([old["id"], *(old["was"] or [])] if like else (mine and mine["was"]) or [])]))


def read(files: Files, path: Path) -> list[Item]:
    """清单上现在的几行。没见过的交给 consent.on_list：他写下它们不会晚于文件最后动过的时刻（ctime：拷过来的文件 mtime 可以是旧的）。读不成、认不出的行：照 load 抛。"""
    items = load(path)
    consent.on_list(files, items, lambda conn, i: line_ids(conn, i, items)[1:], int(path.stat().st_ctime * 1000) if items else 0)
    return items


def unread(files: Files, path: Path) -> list[str]:
    """往外发以前读一遍，没读成的返回它的名字（consent.waiting）：里面可能刚写了别往外发。不管什么原因，有一行写错了的也算。
    和 memory.unread 一样，原因写进日志，什么都不抛；写错了哪一行，心跳告诉他。"""
    try:
        read(files, path)
    except Exception as e:  # noqa: BLE001 —— 没读成就不能照开着的授权发，这一轮照常在本机答
        log.warning("%s 没读成：%s", path.name, where(e))
        return [path.name]
    return []


def hear(app) -> None:
    """后台：读一遍，还没认的一行一行认。读不成、写错了的，心跳告诉他。连不上本机模型：抛 ModelUnavailable，过会儿再来。"""
    try:
        items = read(app.memory_files(), Path(app.s.checklist))
    except (OSError, handfile.Unreadable, ChecklistError):
        return
    with app.pool.connection() as conn:
        todo = consent.unheard_lines(conn)
    for item in items:
        if item.id in todo:
            consent.line(app, item.id, item.what)
