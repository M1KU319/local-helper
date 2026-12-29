"""采集器共用的搬法：一页一页搬，书签只走到有着落的地方。

书签说的是“编号不大于它的，每一个都有着落”：收进了总账，或者问过、那头已经没有了。编号中间有空号是正常的。
一个没搬成，分三种：
  · 断了（连不上、断在半路、令牌不对）：重新问那头一声就知道，这一轮到此为止，书签还在原处，等会儿从那儿再来。
    总账整批不收、和哪一条没关系的（refused_whole）也到此为止：什么都不再写，连停住了也不记。
  · 它自己坏了（那头还在，别的都成，就它不成）：记进 stuck，书签停在它前面，后面的照搬，看到哪儿了记在 ahead。
    每一轮再试它们，搬成了就划掉。那头先把它删了：划掉，说一声，记进 lost——它丢了，和搬成了不是一回事。
  · 一页里一个都没成，说不准是谁的毛病：先往后看，后面有成的，就是它们自己坏了。连着 PAGES 页都没有，看这张表现在最后的一页：
    有成的，前面那些记进 stuck，接着往后搬；还是没有，就是那头整个不行：书签不动，从第几个起、为什么、哪天开始的记进 down，下一轮再来。
停了很久（那头不行、采集器自己没跑），那头从旧的删起，还没看过的也删了：看那头现在最早的是第几个（first），书签和它中间的都丢了，记进 lost。
第一次搬以前就删了的不归它管：书签从那头现在最早的那个起。最早的是第几个，头一轮没问出来，就还是第一次（down 里的 fresh）。
stuck 和 down 都没有 = 书签以前的每一个都有着落，也没有停住。`local-helper status` 里那个来源的 stuck、lost 看得见。
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Callable

import httpx

from local_helper.client import UploadError, storable
from local_helper.errors import where

log = logging.getLogger("collectors.drain")
PAGES = 5       # 连着这么多页一个都没成：去看最后一页，不一页一页敲到底
RETRY = 20      # 秒。每一轮最多花这么久再试以前没搬成的，次序是随机的：多得试不完时，每一个都轮得到

# 一行搬成的样子：（几条记录，它们引用的文件）。没有记录：不用搬。None：那头已经没有它的文件了，搬不成
Moved = tuple[list[dict], dict] | None


class NotNow(Exception):
    """这张表（这个邮箱文件夹）这一轮搬不动，书签没动，下一轮再来，别的表照搬；或者这一个搬不了。原因是我们自己写的话，不抄原文。"""


@dataclass(frozen=True)
class Mark:
    """一张表搬到哪儿了。done 是书签。
      ahead  看到第几行。
      stuck  看过、没搬成、还在那头的，{编号: 为什么（哪天起）}。
      down   停住了：{from: 从第几个起, why: 为什么, day: 哪天开始的, ids: 试过的那几个}。一行都列不出来的没有 ids；
             连那头最早的是第几个都没问出来过的，另有 fresh: true。
      lost   没搬成、那头又删掉了的：{n: 一共几个（没看过就删了的按编号数，中间本来就空着的号也在里面）, last: 最后一个的编号,
             why: 它为什么没搬成, day: 哪天发现的}。"""

    ahead: int = 0
    stuck: dict[int, str] = field(default_factory=dict)
    down: dict = field(default_factory=dict)
    lost: dict = field(default_factory=dict)

    @property
    def done(self) -> int:
        return min(self.stuck, default=self.ahead + 1) - 1

    @property
    def fresh(self) -> bool:
        """第一次搬，还不知道从第几个起归它管：什么都没走过，也没停住过；或者停住了，那头最早的是第几个也没问出来过。"""
        return not self.ahead and (not self.down or "fresh" in self.down)

    def more(self) -> dict:
        """书签以外要一起存的，lost 另存。每一个都有着落、也没有停住：空的。"""
        return ({"ahead": self.ahead, "stuck": {str(i): why for i, why in sorted(self.stuck.items())}} if self.stuck else {}) \
            | ({"down": self.down} if self.down else {})

    @classmethod
    def load(cls, done: int, more: dict, lost: dict) -> "Mark":
        return cls(more.get("ahead", done), {int(i): why for i, why in more.get("stuck", {}).items()}, more.get("down", {}), lost)

    def halt(self, first: int, why: str, **more) -> "Mark":
        """从第 first 个起停住了。本来就停着的，日子还是开始的那天。"""
        return replace(self, down={"day": str(date.today()), **self.begin().down, "from": first, "why": why, **more})

    def begin(self, first: int = 1) -> "Mark":
        """第一次搬，那头现在最早的是第 first 个：从它起归这里管。"""
        return replace(self, ahead=max(self.ahead, first - 1), down={k: v for k, v in self.down.items() if k != "fresh"})

    def lose(self, gone: dict[int, str]) -> "Mark":
        """gone（{编号: 为什么没搬成}）丢了：从 stuck 里划掉，记个数。"""
        if not gone:
            return self
        last = max(gone)
        return replace(self, stuck={i: why for i, why in self.stuck.items() if i not in gone})._lost(len(gone), last, gone[last])

    def lose_until(self, first: int) -> "Mark":
        """那头现在最早的是第 first 个：看到的那一个和它中间的，没看过就删了。接着从 first 看。"""
        return replace(self, ahead=first - 1)._lost(first - 1 - self.ahead, first - 1, self.down.get("why", "采集器停着的时候那头删了"))

    def _lost(self, n: int, last: int, why: str) -> "Mark":
        return replace(self, lost={"n": self.lost.get("n", 0) + n, "last": last, "why": why, "day": str(date.today())})


def refused_whole(e: Exception) -> bool:
    """总账整批不收，和里面哪一条没关系（docs/collector-contract.md 第 10 节）：这个来源不让收（403），书签不让这样换（409），
    批次头不对（422，不对的是第 1 行：Client.upload 的第 1 行总是批次头）。拆开、换个样子再送就是绕过它：原样抛，这一轮到此为止。
    某一条不对、缺文件、这批太大的不算：照旧一个一个来。"""
    if not isinstance(e, UploadError):
        return False
    body = e.body if isinstance(e.body, dict) else {}
    return (e.status == 403 or e.bookmark_changed or (e.status, body.get("error")) == (409, "bookmark_protected")
            or (e.status, body.get("error")) == (422, "bad_batch") and any(b["line"] == 1 for b in body.get("bad", [])))


def each(rows: dict[int, Any], do: Callable[[dict[int, Any]], dict], alive: Callable[[], object]) -> dict[int, Any]:
    """rows 一起做：do(rows) → {编号: 结果}，每一个都要有结果。不成就先问那头还在不在（不在由 alive 抛出去），
    在就一个一个做，坏的那一个的结果是它的错（Exception）。它是什么错都可能，所以这里什么错都接，只有总账整批不收的（refused_whole）原样抛。"""
    if not rows:
        return {}
    try:
        got = do(rows)
        return {i: got[i] for i in rows}
    except Exception as e:  # noqa: BLE001
        if refused_whole(e):
            raise
        alive()
        if len(rows) == 1:
            return dict.fromkeys(rows, e)
    return {i: got for i, row in rows.items() for got in each({i: row}, do, alive).values()}


def said(e: Exception) -> str:
    """为什么没成，写进书签（status 里看得到）和日志。连不上、总账不收、我们自己写的话：照写。别的只写类型和在哪一行：
    里面可能抄着信和屏幕上的字（imaplib 会把看不懂的那一行整个写进去），写在这两处，彻底删除清不到。"""
    if not isinstance(e, (NotNow, UploadError, httpx.HTTPError, OSError)):
        return where(e)
    first = (storable(str(e)).splitlines() or [""])[0][:200]
    return first if isinstance(e, NotNow) else f"{type(e).__name__}：{first}"


def tell(what: str, bad: dict[int, str], gone: dict[int, str]) -> None:
    for i, why in bad.items():
        log.warning("%s：第 %d 个没搬成，书签停在它前面，后面的照搬，每一轮再试它：%s", what, i, why)
    for i, why in gone.items():
        log.warning("%s：第 %d 个丢了，那头已经把它删了。一直没搬成是因为：%s", what, i, why)


def last_page(after: Callable[[int], dict[int, Any]], at: int) -> dict[int, Any]:
    """at 后面最后的那一页。after 只会从前往后列：先成倍往后跳、再折半，找到最后一个；再往前退，退到一页刚好还够得着它。"""
    if not after(at):
        return {}
    lo, hi = at, at + 1                 # lo 后面还有；hi 后面没有了
    while after(hi):
        lo, hi = hi, hi + 2 * (hi - at)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if after(mid) else (lo, mid)
    page, back = after(lo), 2
    while hi - back > at and (wider := after(hi - back)) and max(wider) >= max(page):
        page, back = wider, back * 2
    return page


def drain(mark: Mark, *, what: str, after: Callable[[int], dict[int, Any]], again: Callable[[int], dict[int, Any]],
          take: Callable[[dict[int, Any]], dict[int, Moved | Exception]],
          upload: Callable[[list[dict], dict, Mark], int], alive: Callable[[], object], ledger: Callable[[], object],
          first: Callable[[], int | None] | None = None) -> int:
    """把 mark 之后的行一页一页搬完，返回新增几条。停住了：记进书签，抛 NotNow。

    after(编号)：编号大于它的一页，按编号从小到大，{编号: 行}，没有了是空的。again(编号)：这一行，那头没有了是空的。
    take(行)：→ {编号: Moved，或者为什么没成}。alive()：那头不在了就抛错；ledger()：总账不在了就抛错。
    upload(记录, 文件, 书签)：书签和这批记录同时生效，返回新增几条。每一次都带着书签，还不该动的带原来的：
      总账不让换这个书签，就一条也收不进去，不会先收了几条、最后才说书签不行。
    first()：那头现在最早的编号，一个都没有是 None。只有从旧的删起、中间空着的编号就是删掉了的，才给。"""
    new = 0
    known = first is None or not mark.fresh         # 知不知道从第几个起归这里管

    def save(to: Mark) -> None:
        nonlocal mark
        if to != mark:
            upload([], {}, to)
            mark = to

    def move(rows: dict[int, Any], then: Callable[[dict, dict, bool], Mark | None]) -> tuple[dict[int, str], dict[int, str], bool]:
        """搬这几行。返回（没成的 {编号: 为什么}，那头没有了的，有没有搬成的）。then(这三样) → 搬完以后的书签，None 是不动。"""
        nonlocal new, mark
        got = each(rows, take, alive)
        bad = {i: said(r) for i, r in got.items() if isinstance(r, Exception)}
        gone = {i: "它的文件已经没有了" for i, r in got.items() if r is None}
        good = {i: r for i, r in got.items() if i not in bad and r and r[0]}
        ok = False
        if good:
            to = then(bad, gone, True) or mark
            try:
                new += upload([r for recs, _ in good.values() for r in recs],
                              {sha: b for _, blobs in good.values() for sha, b in blobs.items()}, to)
                mark = to
                return bad, gone, True
            except Exception as e:  # noqa: BLE001  这一批太大，或者里面有一条总账不收：一个一个来
                if refused_whole(e):
                    raise
                ledger()                            # 总账断了，由这一句抛出去
            for i, (recs, blobs) in good.items():
                try:
                    new += upload(recs, blobs, mark)
                    ok = True
                except Exception as e:  # noqa: BLE001
                    if refused_whole(e):
                        raise
                    ledger()
                    bad[i] = said(e)
        if to := then(bad, gone, ok):
            save(to)
        return bad, gone, ok

    def retry() -> None:
        """以前没搬成的，再试。"""
        end, back = time.monotonic() + RETRY, 0
        for i in random.sample(sorted(mark.stuck), len(mark.stuck)):
            if time.monotonic() > end:
                break
            why = mark.stuck[i]
            rest = replace(mark, stuck={k: w for k, w in mark.stuck.items() if k != i})
            rows = each({i: i}, lambda _: {i: again(i)}, alive)[i]
            if isinstance(rows, Exception):         # 连它还在不在都问不出来
                continue
            if rows:
                bad, gone, _ = move(rows, lambda bad, gone, _: None if bad else rest.lose({i: why} if gone else {}))
            else:
                bad, gone = {}, {i: why}
                save(rest.lose(gone))
            tell(what, {}, {i: why} if gone else {})
            back += not (bad or gone)
        if back:
            log.info("%s：以前没搬成的，搬成了 %d 个，还剩 %d 个", what, back, len(mark.stuck))

    def outlived() -> None:
        """停住的时候试过的那几个里，那头已经删掉的：丢了，书签走过它们。再看没试过的：那头现在最早的比书签后面的一个还晚，中间的也丢了。
        第一次搬：以前就删了的不算，从最早的那个搬起。"""
        nonlocal known
        if ids := mark.down.get("ids"):
            at, here = mark.ahead, set()
            while at < ids[-1] and (rows := after(at)):
                at, here = max(rows), here | set(rows)
            gone, left = {i: mark.down["why"] for i in ids if i not in here and not again(i)}, [i for i in ids if i in here]
            save(replace(mark, ahead=left[0] - 1 if left else ids[-1], down={**mark.down, "ids": left}).lose(gone))
            tell(what, {}, gone)
        if first and (begin := first()):
            if not known:
                save(mark.begin(begin))
                known = True
            elif begin > mark.ahead + 1:
                log.warning("%s：第 %d 到第 %d 个丢了，还没看过，那头已经删了", what, mark.ahead + 1, begin - 1)
                save(mark.lose_until(begin))

    def onward() -> Mark | None:
        """往后搬。停住了：返回停住的样子。"""
        at, doubt, lost, pages = mark.ahead, {}, {}, 0

        def passed(bad: dict[int, str], gone: dict[int, str]) -> Mark:
            """走到 at，后面有成的：没成的是它们自己坏了。"""
            return Mark(at, {**mark.stuck, **{i: f"{why}（{date.today()} 起）" for i, why in bad.items()}}, {}, mark.lost).lose(gone)

        while rows := after(at):
            at = max(rows)
            bad, gone, ok = move(rows, lambda bad, gone, ok: passed({**doubt, **bad}, {**lost, **gone}) if ok or not (doubt or bad) else None)
            doubt, lost = {**doubt, **bad}, {**lost, **gone}
            if doubt and not ok:
                pages += 1
                if pages < PAGES:
                    continue
                # 最后一页里搬成了的，走到那儿会再搬一遍，还是同一条
                if not move(last_page(after, at), lambda *_: None)[2]:
                    break
                save(passed(doubt, lost))
            tell(what, doubt, lost)
            doubt, lost, pages = {}, {}, 0
        return mark.halt(min(doubt), doubt[min(doubt)], ids=sorted(doubt)) if doubt else None

    try:
        outlived()
        retry()
        halted = onward()
    except Exception as e:  # noqa: BLE001
        if refused_whole(e):            # 停住了也是写在书签里的，一样不收
            raise
        alive()                         # 那头断了、令牌不对：由这一句抛出去，这一轮到此为止
        halted = mark.halt(mark.ahead + 1, said(e), **({} if known else {"fresh": True}))
    save(halted or replace(mark, down={}))
    if halted:
        raise NotNow(f"从第 {mark.down['from']} 个起停住了（{mark.down['day']} 起）：{mark.down['why']}")
    return new
