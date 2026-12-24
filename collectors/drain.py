"""采集器共用的搬法：一页一页搬，书签只走到有着落的地方。

书签说的是“编号不大于它的，每一个都有着落”：收进了总账，或者问过、那头已经没有了。编号中间有空号是正常的。
一个没搬成，分三种：
  · 断了（连不上、断在半路、令牌不对）：重新问那头一声就知道，这一轮到此为止，书签还在原处，等会儿从那儿再来。
  · 它自己坏了（那头还在，别的都成，就它不成）：记进 stuck，书签停在它前面，后面的照搬，看到哪儿了记在 ahead。
    每一轮先把 stuck 里的再试一遍，搬成了、或者那头没有了，就划掉。`local-helper status` 里那个来源的 stuck 看得见。
  · 一页里一个都没成，说不准是谁的毛病：先往后看，后面有成的，就是它们自己坏了；一直没有，书签不动，下一轮再来。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

import httpx

from local_helper.client import UploadError, storable
from local_helper.errors import where

log = logging.getLogger("collectors.drain")
AGAIN = 20      # 没搬成的一次再试几个
PAGES = 5       # 连着这么多页一个都没成：不再往后敲，当成那头整个不行

Moved = tuple[list[dict], dict]      # 一行搬成的样子：（几条记录，它们引用的文件）。没有记录：不用搬，或者那头已经没有了


class NotNow(Exception):
    """这张表（这个邮箱文件夹）这一轮搬不动，书签没动，下一轮再来，别的表照搬；或者这一个搬不了。原因是我们自己写的话，不抄原文。"""


@dataclass(frozen=True)
class Mark:
    """一张表搬到哪儿了。ahead：看到第几行；stuck：看过、没搬成、还在那头的 {编号: 为什么}。done 是书签。"""

    ahead: int = 0
    stuck: dict[int, str] = field(default_factory=dict)

    @property
    def done(self) -> int:
        return min(self.stuck, default=self.ahead + 1) - 1

    def more(self) -> dict:
        """书签以外要一起存的：都搬成了就没有。"""
        return {"ahead": self.ahead, "stuck": {str(i): why for i, why in sorted(self.stuck.items())}} if self.stuck else {}

    @classmethod
    def load(cls, done: int, more: dict) -> "Mark":
        return cls(more.get("ahead", done), {int(i): why for i, why in more.get("stuck", {}).items()})


def each(rows: dict[int, Any], do: Callable[[dict[int, Any]], dict], alive: Callable[[], object]) -> dict[int, Any]:
    """rows 一起做：do(rows) → {编号: 结果}，每一个都要有结果。不成就先问那头还在不在（不在由 alive 抛出去），
    在就一个一个做，坏的那一个的结果是它的错（Exception）。它是什么错都可能，所以这里什么错都接。"""
    if not rows:
        return {}
    try:
        got = do(rows)
        return {i: got[i] for i in rows}
    except Exception as e:  # noqa: BLE001
        alive()
        if len(rows) == 1:
            return dict.fromkeys(rows, e)
    return {i: got for i, row in rows.items() for got in each({i: row}, do, alive).values()}


def said(e: Exception) -> str:
    """为什么没成，写进书签（status 里看得到）和日志。连不上、总账不收、我们自己写的话：照写。别的只写类型和在哪一行：
    里面可能抄着信和屏幕上的字（imaplib 会把看不懂的那一行整个写进去），写在这两处，彻底删除清不到。"""
    if not isinstance(e, (NotNow, UploadError, httpx.HTTPError, OSError)):
        return where(e)
    return f"{type(e).__name__}：{(storable(str(e)).splitlines() or [''])[0][:200]}"


def drain(mark: Mark, *, what: str, after: Callable[[int], dict[int, Any]], again: Callable[[list[int]], dict[int, Any]],
          take: Callable[[dict[int, Any]], dict[int, Moved | Exception]],
          upload: Callable[[list[dict], dict, Mark | None], int], alive: Callable[[], object]) -> int:
    """把 mark 之后的行一页一页搬完，返回新增几条。

    after(编号)：编号大于它的一页，按编号从小到大，{编号: 行}，没有了是空的。again(编号们)：这几行里还在那头的。
    take(行)：→ {编号: Moved，或者为什么没成}。alive()：那头不在了就抛错。
    upload(记录, 文件, 书签)：书签和这批记录同时生效，返回新增几条；书签是 None 就只传记录。"""
    new = 0

    def server_alive() -> None:
        upload([], {}, mark)

    def move(rows: dict[int, Any], then: Callable[[dict[int, str]], Mark | None]) -> dict[int, str]:
        """搬这几行。then(没成的) → 搬完以后的书签，None 是不动。返回没成的。"""
        nonlocal new, mark
        got = each(rows, take, alive)
        bad = {i: f"{said(r)}（{date.today()} 起）" for i, r in got.items() if isinstance(r, Exception)}
        good = {i: r for i, r in got.items() if i not in bad and r[0]}
        if good:
            to = then(bad)
            try:
                new += upload([r for recs, _ in good.values() for r in recs],
                              {sha: b for _, blobs in good.values() for sha, b in blobs.items()}, to)
                mark = to or mark
                return bad
            except Exception:  # noqa: BLE001  这一批太大，或者里面有一条总账不收：一个一个来
                server_alive()
            for i, (recs, blobs) in good.items():
                try:
                    new += upload(recs, blobs, None)
                except Exception as e:  # noqa: BLE001
                    server_alive()
                    bad[i] = f"{said(e)}（{date.today()} 起）"
        if (to := then(bad)) is not None:
            upload([], {}, to)
            mark = to
        return bad

    old = sorted(mark.stuck)
    for n in range(0, len(old), AGAIN):
        ids = old[n:n + AGAIN]

        def tried(bad: dict[int, str]) -> Mark | None:
            left = {i: why for i, why in mark.stuck.items() if i not in ids or i in bad}
            return Mark(mark.ahead, left) if len(left) < len(mark.stuck) else None

        move(again(ids), tried)
    if len(mark.stuck) < len(old):
        log.info("%s：以前没搬成的，有 %d 个搬成了或者那头已经没有了，还剩 %d 个", what, len(old) - len(mark.stuck), len(mark.stuck))

    at, doubt, pages = mark.ahead, {}, 0
    while pages < PAGES and (rows := after(at)):
        at = max(rows)

        def onward(bad: dict[int, str]) -> Mark | None:
            return None if len(bad) == len(rows) else Mark(at, {**mark.stuck, **doubt, **bad})

        bad = move(rows, onward)
        if len(bad) == len(rows):
            doubt, pages = {**doubt, **bad}, pages + 1
            continue
        for i, why in {**doubt, **bad}.items():
            log.warning("%s：第 %d 个没搬成，书签停在它前面，后面的照搬，每一轮再试它：%s", what, i, why)
        doubt, pages = {}, 0
    if doubt:
        first = min(doubt)
        raise NotNow(f"从第 {first} 个起一个都没成：{doubt[first]}")
    return new
