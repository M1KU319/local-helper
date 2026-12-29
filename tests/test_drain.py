"""采集器共用的搬法（collectors/drain.py）：两头都是假的，随机地坏、断、删，看书签守不守得住。"""

from __future__ import annotations

import random

import httpx
import pytest

from collectors import drain
from collectors.drain import Mark, NotNow, last_page
from local_helper.client import UploadError


def test_last_page_is_the_end_of_the_table():
    for seed in range(300):
        rnd = random.Random(seed)
        n, size, at = rnd.randint(0, 400), rnd.randint(1, 20), rnd.randint(0, 50)
        rows = sorted(rnd.sample(range(1, rnd.choice((500, 100_000))), n))
        asked = []

        def after(i: int) -> dict:
            asked.append(i)
            return {r: r for r in [r for r in rows if r > i][:size]}
        page = last_page(after, at)
        left = [r for r in rows if r > at]
        assert list(page) == left[len(left) - len(page):] and bool(page) == bool(left)      # 就是最后那几个
        assert len(asked) < 60


class World:
    """一张表、一本总账。rows：编号 → 好的（ok）、取不出来（bad）、总账不收（refused）、不用搬（skip）、文件没了（none）。"""

    def __init__(self, rnd: random.Random):
        self.rnd, self.rows, self.next = rnd, {}, 1
        self.ledger: set[int] = set()
        self.saved = Mark()
        self.first = None                   # 那头从旧的删起的：现在最早的是第几个
        self.dead = 0                       # 接下来第几次问那头时断一下，0 是不断
        self.cut = 0                        # 接下来第几次写总账时断，0 是不断；断的时候可能已经写进去了

    def add(self, n: int, kinds: list[str]) -> None:
        for _ in range(n):
            self.next += self.rnd.choice((1, 1, 1, 3))
            self.rows[self.next] = self.rnd.choice(kinds)
            self.next += 1

    def ask(self) -> None:
        if self.dead:
            self.dead -= 1
            if not self.dead:
                self.dead = 1               # 断了就一直断着，到这一轮完
                raise httpx.ConnectError("那头断了")

    def after(self, i: int) -> dict:
        self.ask()
        return {r: r for r in sorted(r for r in self.rows if r > i)[:7]}

    def again(self, i: int) -> dict:
        self.ask()
        return {i: i} if i in self.rows else {}

    def take(self, rows: dict) -> dict:
        self.ask()
        if self.rnd.random() < 0.5 and any(self.rows[i] == "bad" for i in rows):
            raise ValueError("一起取就整批不成")
        return {i: {"ok": ([i], {}), "refused": ([i], {}), "skip": ([], {}), "none": None,
                    "bad": ValueError("坏的")}[self.rows[i]] for i in rows}

    def upload(self, recs: list, blobs: dict, mark: Mark | None) -> int:
        if self.cut:
            self.cut -= 1
            if not self.cut:
                self.cut = 1
                if self.rnd.random() < 0.5:
                    self._write(recs, mark)      # 写进去了，回答没收到
                raise httpx.ReadError("总账断了")
        return self._write(recs, mark)

    def ledger_there(self) -> None:
        if self.cut:
            self.upload([], {}, None)

    def _write(self, recs: list, mark: Mark | None) -> int:
        if any(self.rows.get(i) == "refused" for i in recs):
            raise ValueError("总账不收")
        new = len(set(recs) - self.ledger)
        self.ledger |= set(recs)
        if mark is not None:
            self.saved = Mark.load(mark.done, mark.more(), mark.lost)      # 存下去再读回来，和真的一样
        return new

    def round(self) -> None:
        try:
            drain.drain(self.saved, what="表", after=self.after, again=self.again, take=self.take, upload=self.upload,
                        alive=self.ask, ledger=self.ledger_there, first=self.first)
        except (NotNow, httpx.TransportError):
            pass


@pytest.mark.parametrize("seed", range(400))
def test_the_bookmark_never_passes_a_row_without_an_answer(seed):
    rnd = random.Random(seed)
    w = World(rnd)
    ever: dict[int, str] = {}
    gone: set[int] = set()                  # 书签里正记着没搬成，那头把它删了的
    for _ in range(12):
        kinds = rnd.choice((["ok"], ["ok", "bad"], ["bad"], ["bad", "skip"], ["ok", "refused", "none", "skip"], ["bad", "none"]))
        w.add(rnd.choice((0, 1, 5, 60)), kinds)
        ever |= w.rows
        w.dead, w.cut = rnd.choice((0, 0, 0, rnd.randint(1, 30))), rnd.choice((0, 0, 0, rnd.randint(1, 8)))
        w.round()
        broke, w.dead, w.cut = bool(w.dead or w.cut), 0, 0
        m = w.saved
        for i, kind in ever.items():
            if i <= m.ahead and i not in m.stuck:        # 走过去的每一个：进了总账，或者那头没有了、不用搬
                assert i in w.ledger or i not in w.rows or w.rows[i] in ("skip", "none"), (i, kind)
        assert m.done < min(m.stuck, default=m.ahead + 1) and not (set(m.stuck) - set(ever))
        assert broke or m.down or not [i for i in w.rows if i > m.ahead]      # 没断，就搬到了头；不然书签里写着停住了
        for i in rnd.sample(sorted(w.rows), len(w.rows) // 8):      # 那头删掉一些、修好一些
            if rnd.random() < 0.5:
                del w.rows[i]
                gone |= {i} & ({*m.stuck, *m.down.get("ids", [])} - w.ledger)
            elif w.rows[i] in ("bad", "refused"):
                w.rows[i] = "ok"
    w.rows = {i: "ok" for i in w.rows}
    w.round()
    m = w.saved
    assert m.more() == {} and set(w.rows) <= w.ledger | {i for i in ever if i <= m.ahead and ever[i] in ("skip", "none")}
    assert m.lost.get("n", 0) >= len(gone)               # 丢了的一个不少地说了


@pytest.mark.parametrize("seed", range(200))
def test_rows_deleted_before_anyone_saw_them_are_counted(seed):
    """那头从旧的删起，停了很久、断了很久：没进总账就删了的，看没看过都数进丢了的，一个不少，也不数两遍。第一次搬以前就删了的不算。"""
    rnd = random.Random(seed)
    w = World(rnd)
    ever: dict[int, str] = {}
    before: set[int] = set()

    busy = False                            # 别的都答，就问最早的那一句不成

    def oldest() -> int | None:
        w.ask()
        if busy:
            raise ValueError("正忙")
        return min(w.rows, default=None)
    w.first = oldest
    for _ in range(12):
        w.add(rnd.choice((0, 5, 40)), rnd.choice((["ok"], ["bad"], ["ok", "bad", "skip"])))
        ever |= w.rows
        w.dead, busy = rnd.choice((0, 0, rnd.randint(1, 3))), rnd.random() < 0.3
        w.round()
        w.dead, busy = 0, False
        old = sorted(w.rows)[:rnd.choice((0, 0, 3, 30, len(w.rows)))]
        before |= set(old) if w.saved.fresh else set()          # 从第几个起归它管还没问出来
        w.rows = {i: "ok" if kind == "bad" and rnd.random() < 0.3 else kind for i, kind in w.rows.items() if i not in old}
    w.add(1, ["ok"])
    w.rows = {i: "ok" if kind == "bad" else kind for i, kind in w.rows.items()}
    w.round()
    m = w.saved
    missing = {i for i, kind in ever.items() if i not in w.ledger and kind != "skip"} - before
    assert m.more() == {} and set(w.rows) <= w.ledger | {i for i in ever if ever[i] == "skip"}
    assert len(missing) <= m.lost.get("n", 0) <= max(w.rows) - len(w.ledger)


# ───────────── 总账整批不收 ─────────────

WHOLE = {"来源不让收": (403, {"error": "not_authorized", "denied": []}), "令牌不能写": (403, {"detail": "这个令牌没有 write 权限"}),
         "书签换过了": (409, {"error": "bookmark_changed", "sources": ["s"]}), "书签只能带条件换": (409, {"error": "bookmark_protected", "sources": ["s"]}),
         "批次头不对": (422, {"error": "bad_batch", "detail": "第 1 行", "bad": [{"line": 1, "error": "批次头"}, {"line": 3, "error": "这一条也不对"}]})}
ONE_BY_ONE = {"一条不对": (422, {"error": "bad_batch", "detail": "第 2 行", "bad": [{"line": 2, "error": "缺少 t_event_ms"}]}),
              "解开以后太大": (422, {"error": "bad_batch", "detail": "太大", "bad": []}), "这批太大": (413, {"detail": "这批太大，请拆小"}),
              "缺文件": (409, {"error": "missing_blobs", "missing": ["0" * 64]}), "总账出错": (500, "出错了")}


def answering(w: World, *errors: UploadError | None) -> list[tuple[list, Mark]]:
    """总账依次这样回答，None 是收下；说完了就一直是最后那一个。返回每一次送的（记录，书签）。"""
    sent, left, write = [], list(errors), w.upload

    def upload(recs: list, blobs: dict, mark: Mark) -> int:
        sent.append((recs, mark))
        if e := left.pop(0) if len(left) > 1 else left[0]:
            raise e
        return write(recs, blobs, mark)
    w.upload = upload
    return sent


@pytest.mark.parametrize("answer", WHOLE.values(), ids=WHOLE)
@pytest.mark.parametrize("where, saved, rows, before, sent", [
    ("一页", Mark(3), {4: "ok", 5: "ok"}, [], [[4, 5]]),
    ("拆开的头一条", Mark(3), {4: "ok", 5: "ok"}, [UploadError(413, None)], [[4, 5], [4]]),
    ("拆开的后一条", Mark(3), {4: "ok", 5: "ok"}, [UploadError(413, None), UploadError(500, None)], [[4, 5], [4], [5]]),
    ("一直坏着，看最后一页", Mark(3), {**{i: "bad" for i in range(4, 60)}, 60: "ok"}, [], [[60]]),
    ("以前没搬成的", Mark(5, {4: "坏的"}), {4: "ok"}, [], [[4]]),
    ("只换书签", Mark(5, {4: "坏的"}), {}, [], [[]]),
    ("停住了", Mark(3), {4: "bad"}, [], [[]])])
def test_a_batch_refused_as_a_whole_ends_the_round(answer, where, saved, rows, before, sent):
    """在哪一步说的都一样：原样抛出去，后面什么都不送。不去掉书签再送，也不再试着写停住了。"""
    w = World(random.Random(0))
    w.rows, w.saved = rows, saved
    tried = answering(w, *before, UploadError(*answer))
    with pytest.raises(UploadError) as e:
        drain.drain(saved, what="表", after=w.after, again=w.again, take=w.take, upload=w.upload, alive=w.ask, ledger=lambda: None)
    assert (e.value.status, e.value.body) == answer
    assert [recs for recs, _ in tried] == sent and w.ledger == set() and w.saved == saved
    assert all(m is not None for _, m in tried)                    # 每一次都带着书签，总账才看得出该不该收


@pytest.mark.parametrize("answer", ONE_BY_ONE.values(), ids=ONE_BY_ONE)
def test_any_other_refusal_is_settled_one_by_one(answer):
    """一页不收、不是整批的事：一条一条送，带着还没动的书签；没收的那一条记下来，别的都收，书签停在它前面。"""
    w = World(random.Random(0))
    w.rows = {4: "ok", 5: "refused", 6: "ok"}
    tried = answering(w, UploadError(*answer), None)
    assert drain.drain(Mark(3), what="表", after=w.after, again=w.again, take=w.take, upload=w.upload, alive=w.ask, ledger=lambda: None) == 2
    assert [(recs, m.done) for recs, m in tried] == [([4, 5, 6], 6), ([4], 3), ([5], 3), ([6], 3), ([], 4)]
    assert w.ledger == {4, 6} and (w.saved.done, w.saved.ahead, set(w.saved.stuck), w.saved.down) == (4, 6, {5}, {})


@pytest.mark.parametrize("answer", WHOLE.values(), ids=WHOLE)
def test_a_folder_import_stops_at_a_batch_refused_as_a_whole(answer):
    """each 也用在没有书签的导入上：整批不收就停，不算在哪一封头上。"""
    asked = []

    def put(rows: dict) -> dict:
        asked.append(list(rows))
        raise UploadError(*answer)
    with pytest.raises(UploadError):
        drain.each({1: "a", 2: "b"}, put, lambda: pytest.fail("还在问"))
    assert asked == [[1, 2]]
