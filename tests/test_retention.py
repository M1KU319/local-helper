"""The retention preview without a database (docs/retention.md). All data is invented.

Real: the files on disk, how the numbers are put together, the scenarios, the decisions (authorization.Rules), the last check, the command.
Faked: the ledger. `Archive` answers each question from its own list of items, by the documented rule and not by the SQL.
That the SQL gives the same is shown in tests/test_retention_ledger.py against a test database.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_retention.py"""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_helper import archive_tools, authorization, cli, coverage, erase, ingest, retention
from local_helper.authorization import ACCESS, ALLOW, ANALYZE, ANY, COLLECT, DENY, DISCLOSE, HERE, RETAIN, REVOKE, Rules
from local_helper.blobstore import BlobStore, blob_key
from local_helper.config import Settings

ROOT = Path(__file__).parents[1]
NOW, T, H = datetime(2026, 12, 20, tzinfo=timezone.utc), 1796810400000, 3_600_000
SCREEN, NOTES, HIDDEN, DEVICE = "mac:screen", "iphone:notes", "mac:example-hidden", "dev_a"
FRAME, NOTE = (SCREEN, "screen.frame"), (NOTES, "note")
OPEN = {(ANY, a, HERE): (ALLOW, None) for a in (COLLECT, RETAIN, ANALYZE)} | {(s, ACCESS, DEVICE): (ALLOW, None) for s in (SCREEN, NOTES, "mac:errand", "mail:me", "iphone:voice")}


def at(hour: float) -> datetime:
    return ingest.ms_to_dt(T + int(hour * H))


# ───────────── an invented ledger ─────────────

@dataclass
class Item:
    """versions: the files of each, as (bytes, role). The last one is current."""
    source: str
    kind: str
    ext_id: str
    hour: float
    versions: list[list[tuple[bytes, str]]] = field(default_factory=lambda: [[]])
    batch: str = "b1"
    gone: bool = False
    image_erased: bool = False
    derived: bool = False


def item(pair, ext_id: str, hour: float, *files: bytes, role: str = "original", **over) -> Item:
    return Item(*pair, ext_id, hour, **{"versions": [[(f, role) for f in files]], **over})


def digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


class Answer(list):
    fetchall = list.copy

    def fetchone(self):
        return self[0] if self else None


class Archive:
    TEXT = 100                                                    # what the entry of one version takes, as text

    def __init__(self, folder: Path, *items: Item, cursors=None, decisions=None):
        (folder / "tmp").mkdir(parents=True)
        self.store, self.items, self.cursors, self.rules = BlobStore(str(folder)), list(items), cursors or {}, Rules(NOW, OPEN if decisions is None else decisions, {})
        self.asked: list[str] = []
        self.revoked, self.erased, self.then = False, False, None
        self.deliver(*items)

    def deliver(self, *items: Item) -> None:
        for raw in {f for i in items for v in i.versions for f, _ in v}:
            path = self.store.root / blob_key(digest(raw))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)

    def file(self, raw: bytes) -> Path:
        return self.store.root / blob_key(digest(raw))

    # what a scoped transaction sees
    def seen(self) -> list[Item]:
        return [i for i in self.items if self.rules.refusal(i.source, ACCESS, DEVICE) is None]

    def chosen(self, args) -> list[Item]:
        sources, kinds, start, end = args[:4]
        assert None in (start, end) or start <= end               # PostgreSQL refuses such a range, it is not an empty one
        pairs = set(zip(sources, kinds, strict=True))
        return [i for i in self.seen() if (i.source, i.kind) in pairs and (start is None or at(i.hour) >= start) and (end is None or at(i.hour) < end)]

    def execute(self, sql: str, args=()) -> Answer:
        self.asked.append(sql)
        links = lambda i: [f for v in i.versions for f, _ in v]      # noqa: E731
        if sql == coverage._COUNTED:
            mine, rows = self.chosen(args), []
            for s, k in zip(*args[:2], strict=True):
                own = [i for i in mine if (i.source, i.kind) == (s, k)]
                files = {f for i in own for f in links(i)}
                rows.append(dict(source=s, kind=k, cursor=self.cursors.get(s), records=sum(not i.gone for i in own), received=None, latest_event=None,
                                 indexes=[], files=len(files), bytes=sum(map(len, files))))
            files = {f for i in mine for f in links(i)}
            return Answer([*rows, dict(source=None, kind=None, files=len(files), bytes=sum(map(len, files)))])
        if sql == retention._USES:
            mine, rows = self.chosen(args), []
            for s, k in zip(*args[:2], strict=True):
                own = [f for i in mine if (i.source, i.kind) == (s, k) for f in links(i)]
                rows += [dict(source=s, kind=k, sha256=digest(f), byte_size=len(f), refs=own.count(f),
                              elsewhere=any(f in links(i) for i in self.seen() if i not in mine)) for f in set(own)]
            return Answer(rows)
        if sql == retention._LINES:
            mine, keys = self.chosen(args), [*zip(*args[:2], strict=True), (None, None)]
            of = {p: [i for i in mine if p == (None, None) or (i.source, i.kind) == p] for p in keys}
            return Answer(dict(source=p[0], kind=p[1], batches=len({i.batch for i in own}), bytes=self.TEXT * sum(len(i.versions) for i in own))
                          for p, own in of.items() if own or p == (None, None))
        if sql == retention._ORIGINALS:
            assert args[5] == args[6] and args[4] == list(retention.FILE_ONLY)
            rows: dict = {}
            for i in self.chosen(args):
                files = [(digest(f) in args[5], role) for f, role in i.versions[-1]]
                if i.kind in args[4] and (False, "original") not in files:
                    state = "derived_only" if i.derived else "missing"
                else:
                    state = "partial" if i.image_erased or any(lost for lost, _ in files) else "present"
                if not i.gone:
                    rows[i.source, i.kind, state] = rows.get((i.source, i.kind, state), 0) + 1
            return Answer(dict(source=s, kind=k, state=x, n=n) for (s, k, x), n in rows.items())
        if sql == retention._ROWS:
            return Answer(dict(name=t, rows=3, bytes=30) for t in (*retention.DERIVED, *retention.BY_MODEL))
        if "DISTINCT source_id, kind" in sql:
            return Answer(dict(source_id=s, kind=k) for s, k in {(i.source, i.kind) for i in self.seen()})
        if "cursor IS NOT NULL" in sql:
            return Answer(dict(source_id=s, cursor=c) for s, c in self.cursors.items() if self.rules.refusal(s, ACCESS, DEVICE) is None)
        if sql == "SELECT source_id FROM sources":
            return Answer(dict(source_id=s) for s in sorted({i.source for i in self.seen()}))
        if "FROM devices" in sql:
            return Answer([{"x": 1}] if args[0] == DEVICE and not self.revoked else [])
        if ingest.ERASE in args:
            return Answer([{"x": 1}] if self.erased else [])
        assert sql.startswith(("SET TRANSACTION", "SELECT pg_advisory_xact_lock_shared")), sql
        return Answer()

    @contextmanager
    def connection(self):
        """One transaction. `then` happens after the first."""
        self.asked.append("BEGIN")
        yield self
        if self.then:
            self.then, then = None, self.then
            then()


@pytest.fixture()
def archive(tmp_path, monkeypatch):
    def make(*items: Item, **over) -> Archive:
        a = Archive(tmp_path / "archive", *items, **over)
        monkeypatch.setattr(authorization, "load", lambda conn: conn.asked.append("load the decisions") or conn.rules)
        monkeypatch.setattr(authorization, "as_reader", lambda conn, device: conn.rules)
        monkeypatch.setattr(erase, "ledger_top", lambda conn: 7)
        return a
    return make


def ask(a: Archive, **over) -> retention.Preview:
    return retention.run(a, a.store, DEVICE, **over)


def allocated(a: Archive, *files: bytes) -> int:
    return sum(a.file(f).stat().st_blocks * 512 for f in files)


def group(p: retention.Preview, name: str) -> retention.Group:
    return next(g for g in p.groups if g.name == name)


def usage(p: retention.Preview, pair) -> retention.Usage:
    return next(u for u in p.usage if (u.source, u.kind) == pair)


def left_out(p: retention.Preview) -> list[tuple]:
    return [(s.name, s.older_records, s.left_out.files, s.left_out.recorded_bytes) for s in p.scenarios]


# ───────────── references and bytes ─────────────

def test_this_working_copy_is_tested():
    assert Path(retention.__file__).is_relative_to(ROOT) and Path(coverage.__file__).is_relative_to(ROOT)


def test_a_shared_file_is_stored_once(archive):
    """The same bytes in two frames, in two versions of one of them, and in a note."""
    media, own = b"m" * 5000, b"n" * 700
    a = archive(item(FRAME, "f1", -1, versions=[[(media, "original")], [(media, "original")]]), item(FRAME, "f2", -2, media, batch="b2"), item(NOTE, "n1", -3, media, own, role="attachment", batch="b2"))
    p = ask(a)
    whole, screen, other = group(p, "all"), group(p, "screen"), group(p, "other")
    assert (whole.references, whole.referenced_bytes) == (5, 4 * 5000 + 700)
    assert (whole.files, whole.recorded_bytes) == (2, 5700) == (p.coverage.files, p.coverage.file_bytes)
    assert whole.stored == retention.Size(bytes=allocated(a, media, own), basis="measured")
    assert (screen.references, screen.files, screen.recorded_bytes) == (3, 1, 5000) and (other.references, other.files, other.recorded_bytes) == (2, 2, 5700)      # in both, so they do not add up
    assert group(p, "tool").files == 0 and whole.records == 3
    assert [(u.references, u.referenced_bytes) for u in p.usage] == [(2, 5700), (3, 15000)]
    # a batch that brought two kinds is one batch. Its size is unknown, the text in it an estimate
    assert [u.batches for u in p.usage] == [1, 2] and p.batches.batches == 2
    assert p.batches.stored == retention.Size(bytes=None, basis="unknown") and p.batches.lines == retention.Size(bytes=400, basis="estimated")


def test_the_groups():
    assert [retention.group(k) for k in ("screen.frame", "screen.ui_event", "errand.step", "errand.page", "errand.said", "note", "screenshot")] == \
        ["screen", "screen", "tool", "tool", "other", "other", "other"]


def test_filters_that_overlap_count_a_file_in_each_and_once_in_all(archive):
    media = b"m" * 5000
    a = archive(item(FRAME, "f1", -10, media), item(FRAME, "f2", -2, media), item(NOTE, "n1", -2, media, role="attachment"))
    seen = {name: group(ask(a, **by), "all") for name, by in {
        "all": {}, "early": dict(start=at(-12), end=at(-5)), "late": dict(start=at(-5), end=at(0)), "both": dict(start=at(-11), end=at(-1)),
        "screen": dict(source=SCREEN), "kind": dict(kinds=["note"]), "late screen": dict(source=SCREEN, start=at(-5)), "none": dict(start=at(5)), "neither": dict(source=SCREEN, kinds=["note"])}.items()}
    assert {k: (g.records, g.references, g.files, g.recorded_bytes) for k, g in seen.items()} == {
        "all": (3, 3, 1, 5000), "early": (1, 1, 1, 5000), "late": (2, 2, 1, 5000), "both": (3, 3, 1, 5000), "screen": (2, 2, 1, 5000), "kind": (1, 1, 1, 5000),
        "late screen": (1, 1, 1, 5000), "none": (0, 0, 0, 0), "neither": (0, 0, 0, 0)}


def test_sparse_short_and_missing_files(archive):
    """The length is not what a file takes on disk, and a file that is not there takes nothing."""
    files = [bytes([n]) * 9000 for n in range(4)]
    whole, sparse, short, gone = files
    a = archive(*(item(NOTE, f"n{n}", -1, f, role="attachment") for n, f in enumerate(files)))
    a.file(sparse).write_bytes(b"")
    os.truncate(a.file(sparse), 9000)
    a.file(short).write_bytes(short[:-1])
    a.file(gone).unlink()
    real, blocks = a.store.stat, {digest(whole): 24, digest(sparse): 8}      # not every file system keeps holes: the numbers are given here

    def stat(key):
        st = real(key)
        return st and SimpleNamespace(st_size=st.st_size, st_blocks=blocks.get(key.rsplit("/", 1)[1], st.st_blocks))
    a.store.stat = stat
    got = group(ask(a), "all")
    assert (got.files, got.recorded_bytes, got.stored.bytes, got.sparse, got.lacking) == (4, 36000, 32 * 512, 1, 2)
    assert usage(ask(a), NOTE).originals == retention.Originals(present=2, partial=2)


def in_place_of(a: Archive, kind: str, raw: bytes, outside: Path) -> None:
    """Something else stands where the file was. The folder has its length, and some of the links lead to its very bytes."""
    path, aside = a.file(raw), outside / "aside.bin"
    outside.mkdir()
    if kind == "folder above leads out":
        path.parent.rename(outside / "moved")
        path.parent.symlink_to(outside / "moved")
        return
    path.rename(a.store.root / "tmp/aside.bin" if kind == "link inside" else aside)
    if kind == "folder":
        path.mkdir()
    else:
        path.symlink_to({"link inside": a.store.root / "tmp/aside.bin", "link out": aside, "link to nothing": outside / "none", "link to itself": path}[kind])


@pytest.mark.parametrize("kind", ["folder", "link out", "link inside", "link to nothing", "link to itself", "folder above leads out"])
def test_what_stands_in_place_of_a_file_is_not_the_file(archive, tmp_path, kind):
    """The length alone does not make it the original. A backup refuses the same (backup._archived_size)."""
    (tmp_path / "empty").mkdir()
    raw, whole, mail = b"m" * (tmp_path / "empty").stat().st_size, b"another letter", ("mail:me", "email")      # as long as an empty folder is here
    a = archive(item(mail, "a", -1, raw), item(mail, "b", -1, whole), item(NOTE, "n", -1, raw, role="attachment"))
    assert usage(ask(a), mail).originals == retention.Originals(present=2) and group(ask(a), "all").lacking == 0      # the control
    in_place_of(a, kind, raw, tmp_path / "outside")
    if kind == "folder":
        assert a.file(raw).stat().st_size == len(raw)
    p = ask(a, keep=[at(0)])
    assert usage(p, mail).originals == retention.Originals(present=1, missing=1) and usage(p, NOTE).originals == retention.Originals(partial=1)
    for told in (group(p, "all"), p.scenarios[-1].left_out):
        assert (told.files, told.recorded_bytes, told.stored.bytes, told.lacking) == (2, len(raw + whole), allocated(a, whole), 1)


def test_a_store_that_is_reached_through_a_link_holds_its_files(archive, tmp_path):
    a = archive(item(("mail:me", "email"), "a", -1, b"letter"))
    (tmp_path / "volume").symlink_to(a.store.root)
    a.store = BlobStore(str(tmp_path / "volume"), create=False)
    assert group(ask(a), "all").lacking == 0 and usage(ask(a), ("mail:me", "email")).originals.present == 1


def test_a_change_of_the_content_at_the_same_length_is_not_seen(archive):
    """The limit of a preview that reads no file. Every preview says so, and so does the page."""
    a = archive(item(("mail:me", "email"), "a", -1, b"letter"))
    a.file(b"letter").write_bytes(b"LETTER")
    p = ask(a)
    assert usage(p, ("mail:me", "email")).originals.present == 1 and any("not read" in n and "same length" in n for n in p.notes)
    assert "looked up, not read" in (ROOT / "docs/retention.md").read_text(encoding="utf-8")


def test_a_store_that_cannot_be_read_is_not_an_empty_one(archive):
    a = archive(item(NOTE, "n1", -1, b"x"))
    (a.store.root / "tmp").rmdir()
    a.file(b"x").unlink()
    with pytest.raises(OSError):
        ask(a)


# ───────────── the original, and whether the source has it ─────────────

def test_what_is_held_of_the_original(archive):
    memo, mail = ("iphone:voice", "voice.memo"), ("mail:me", "email")
    lost = [b"lost %d" % n for n in range(5)]
    a = archive(item(memo, "here", -1, b"audio"), item(memo, "text", -2, lost[0], derived=True), item(memo, "nothing", -3, lost[1]),
                item(mail, "part", -1, versions=[[(b"eml", "original"), (lost[2], "attachment")]]),
                item(NOTE, "words", -1), item(NOTE, "picture", -2, lost[3], derived=True), item(NOTE, "old", -3, versions=[[(lost[4], "original")], [(b"new", "original")]]),
                item(NOTE, "deleted there", -4, lost[3], gone=True), item(FRAME, "f1", -1, image_erased=True, derived=True))
    for f in lost:
        a.file(f).unlink()
    p = ask(a)
    O = retention.Originals      # noqa: E741
    assert {(u.source, u.kind): u.originals for u in p.usage} == {
        memo: O(present=1, derived_only=1, missing=1), mail: O(partial=1), NOTE: O(present=2, partial=1),      # a note without its picture still has its own words
        FRAME: O(partial=1)}
    for u, c in zip(p.usage, p.coverage.items, strict=True):
        assert sum(u.originals.model_dump().values()) == c.records
    assert "eras" not in json.dumps([u.model_dump(mode="json") for u in p.usage])                              # the reason is not told
    assert {u.again.state for u in p.usage} == {"unknown"}                                                    # and nothing follows for the source


@pytest.mark.parametrize("kind", retention.FILE_ONLY)
def test_an_item_that_is_a_file_needs_that_file(archive, kind):
    """Also if its entry never named one, or names only something else. What an older version had is not the original of the current one."""
    pair, lost, other = (NOTES, kind), b"lost", b"other"
    a = archive(item(pair, "none", -1), item(pair, "none, but text", -1, derived=True), item(pair, "only another", -1, other, role="attachment"),
                item(pair, "only another, but text", -1, other, role="attachment", derived=True), item(pair, "earlier", -1, versions=[[(b"was", "original")], []]),
                item(pair, "here", -2, b"file"), item(pair, "here, once more", -2, versions=[[], [(b"file", "original")]]),
                item(pair, "here, without the other", -2, versions=[[(b"file", "original"), (lost, "attachment")]]), item(pair, "deleted there", -3, gone=True))
    a.file(lost).unlink()
    p = ask(a)
    assert usage(p, pair).originals == retention.Originals(present=2, partial=1, derived_only=2, missing=3) and p.coverage.items[0].records == 8


def test_an_item_that_need_not_have_a_file_is_present_without_one(archive):
    """Its entry is the original. A file that it names has to be there all the same, whatever its role is."""
    pairs = [(NOTES, k) for k in ("example.new", "note", "screen.elements", "screen.frame", "share")]
    a = archive(*(item(p, "words", -1) for p in pairs), *(item(p, "with a file", -1, b"file", role="attachment") for p in pairs), *(item(p, "without it", -1, b"lost") for p in pairs))
    a.file(b"lost").unlink()
    assert [u.originals for u in ask(a).usage] == [retention.Originals(present=2, partial=1)] * len(pairs)


def test_the_items_that_are_files_are_the_ones_of_the_protocol():
    """docs/protocol.md section 4 gives each of them a file without a condition. A shared item, a frame and its elements may come without."""
    page = (ROOT / "docs/protocol.md").read_text(encoding="utf-8")
    rows = [[c.strip() for c in line.strip("|").split("|")] for line in page.split("\n## 4. ")[1].split("\n## 5. ")[0].splitlines() if line.startswith("| ")]
    files = {k.strip("`"): row[-1] for row in rows for k in row[1:3] if k.strip("`") in {*retention.FILE_ONLY, "share", "screen.frame", "screen.elements"}}
    assert {k: files[k] for k in retention.FILE_ONLY} == {"email": "整封邮件的原始字节", "photo": "原图", "screen.video": "MP4（`video/mp4`）", "screenshot": "原图", "voice.memo": "录音"}
    assert files.keys() - {*retention.FILE_ONLY} == {"share", "screen.frame", "screen.elements"}


def said(**over) -> dict:
    return {"observed": {"kind": FRAME[1], "tried_ms": T, "result": "read", "read_ms": T, "reach_ms": T - 5 * H, "fidelity": "full", **over}}


@pytest.mark.parametrize("cursor,state,since", [
    (None, "unknown", None), ({"a": {"id": 1}}, "unknown", None), ({"a": said(reach_ms=None)}, "unknown", None),
    ({"a": said(result="surprise")}, "unknown", None), ({"a": said(available=9, reach_ms=None)}, "unknown", None),
    ({"a": said()}, "stated", -5), ({"a": said(), "b": said(reach_ms=T - 2 * H)}, "stated", -2),              # every stream, so the later one
    ({"a": said(), "b": said(reach_ms=None)}, "unknown", None),
    ({"a": said(result="partial", read_ms=None)}, "stated", -5),
    *(({"a": said(result=r, read_ms=None)}, "not_now", None) for r in retention.UNREADABLE),
    ({"a": {**said(), "down": {"day": "2026-12-09", "why": "secret"}}}, "not_now", None),
    ({"a": said(), "b": said(result="failed", read_ms=None)}, "not_now", None),
])
def test_only_a_statement_is_evidence_that_the_source_has_it(archive, cursor, state, since):
    """Whatever is held here: the same with the file and without it."""
    a = archive(item(FRAME, "f1", -1, b"x"), cursors={SCREEN: cursor})
    held = usage(ask(a), FRAME)
    a.file(b"x").unlink()
    lost = usage(ask(a), FRAME)
    assert held.again == lost.again and (held.originals.present, lost.originals.partial) == (1, 1)
    assert (held.again.state, held.again.since) == (state, None if since is None else at(since)) and "secret" not in held.model_dump_json()
    assert held.again.loss_stated is False


GAP = {"from_ms": T - 4 * H, "to_ms": T - 2 * H}


LOST = said(gaps=[{**GAP, "state": "lost"}])


@pytest.mark.parametrize("entry,loss,after", [
    (said(), False, False), (said(gaps=[]), False, False), (said(gaps=[{**GAP, "state": "pending", "n": 1}]), False, False),
    *(({**said(), "lost": x}, False, False) for x in (None, {})),
    (LOST, True, False), (said(gaps=[{**GAP, "state": "lost", "n": 1}]), True, False), ({**said(), "lost": {"n": 3}}, True, True), ({**said(), "lost": {"n": 3, "unproven": 0}}, True, True),
    # no number holds, so perhaps nothing was lost
    *(({**said(), "lost": x}, None, None) for x in ({"n": 0, "unknown": True}, {"n": 3, "unknown": True}, {"n": 1, "unproven": 1}, {"n": 0}, {"n": True}, {"why": "purged"}, "broken", [], 0)),
    ({**LOST, "lost": {"n": 0, "unknown": True}}, True, None), ({**LOST, "lost": "broken"}, True, None),      # the gap holds all the same, where it lies
])
def test_a_loss_that_is_stated_stands_beside_how_far_the_source_goes(archive, entry, loss, after):
    """after: in a later part of the time. A gap counts in the part it lies in, a number of items in every part."""
    a = archive(item(FRAME, "f1", -1), cursors={SCREEN: {"a": entry, "b": said()}})
    got = usage(ask(a), FRAME).again
    assert (got.state, got.since, got.loss_stated) == ("stated", at(-5), loss)
    assert usage(ask(a, start=at(-1.5)), FRAME).again.loss_stated is after
    a.cursors[SCREEN]["b"] = {**said(), "lost": {"n": 2}}          # what one stream leaves open does not take back what another one states
    assert usage(ask(a), FRAME).again.loss_stated is True


@pytest.mark.parametrize("lost,loss", [({"n": 2}, True), ({"n": 2, "unknown": True}, None), (None, False)])
def test_what_is_stated_is_about_the_streams_of_one_kind(archive, lost, loss):
    """Two streams under one source: the frames can be read, the recordings cannot. Neither says anything about the other, or about a kind without a statement."""
    video, layout = (SCREEN, "screen.video"), (SCREEN, "screen.layout")
    failed = {**said(kind="screen.video", result="failed", read_ms=None, fidelity="partial"), "lost": lost}
    a = archive(item(FRAME, "f1", -1), item(video, "v1", -1, b"video"), item(layout, "l1", -1))
    for cursor in ({"a": said(), "b": failed}, {"observed": {"a": said()["observed"], "b": failed["observed"]}, "lost": {"b": lost or {}}}):      # an entry each, or one for both
        a.cursors = {SCREEN: cursor}
        p = ask(a)
        told = {u.kind: (u.again.state, u.again.since, u.again.fidelity, u.again.loss_stated) for u in p.usage}
        assert told == {"screen.frame": ("stated", at(-5), "full", False), "screen.video": ("not_now", None, "partial", loss), "screen.layout": ("unknown", None, None, False)}
    assert not any("about a whole source" in n for n in p.notes) and any("this source and this kind" in n for n in p.notes)


def test_a_source_that_may_not_be_collected_gives_nothing_again(archive):
    a = archive(item(FRAME, "f1", -1, b"x"), cursors={SCREEN: {"a": said(fidelity="partial")}}, decisions={**OPEN, (SCREEN, COLLECT, HERE): (REVOKE, None)})
    got = usage(ask(a), FRAME)
    assert (got.again.state, got.again.fidelity, got.again.stated_at, got.originals.present) == ("not_now", "partial", at(0), 1)


def test_what_models_wrote_is_unknown_while_it_may_not_be_read(archive):
    a = archive(item(FRAME, "f1", -1))
    assert {d.name: (d.rows, d.content.bytes, d.content.basis) for d in ask(a).derived} == dict.fromkeys((*retention.DERIVED, *retention.BY_MODEL), (3, 30, "estimated"))
    a.rules = Rules(NOW, {k: v for k, v in OPEN.items() if k[1] != ANALYZE}, {})
    got = {d.name: (d.rows, d.content.bytes, d.content.basis) for d in ask(a).derived}
    assert {n for n, x in got.items() if x == (None, None, "unknown")} == set(retention.BY_MODEL)


# ───────────── scenarios ─────────────

def test_everything_is_kept_unless_another_scenario_is_asked_for(archive):
    p = ask(archive(item(FRAME, "f1", -1, b"x")))
    assert left_out(p) == [("keep_everything", 0, 0, 0)]


def test_several_scenarios(archive):
    """Old, new, both of the screen, screen and note, and an old note of its own."""
    old, new, both, mixed, note, page = (bytes([n]) * 10 ** (n - 1) for n in range(1, 7))
    a = archive(item(FRAME, "f1", -30, old, both, mixed), item(FRAME, "f2", -3, new, both), item(NOTE, "n1", -30, note, role="attachment"),
                item(NOTE, "n2", -30, mixed, role="attachment"), item(("mac:errand", "errand.page"), "e1", -20, page))
    p = ask(a, keep=[at(-25), at(-10), at(-10), at(9)])
    assert left_out(p) == [
        ("keep_everything", 0, 0, 0),
        ("screen_and_tool_since", 1, 1, len(old)), ("everything_since", 3, 3, len(old + mixed + note)),        # the note keeps `mixed` in the first
        ("screen_and_tool_since", 2, 2, len(old + page)), ("everything_since", 4, 4, len(old + mixed + note + page)),
        ("screen_and_tool_since", 3, 4, len(old + page + new + both)), ("everything_since", 5, 6, len(old + new + both + mixed + note + page))]
    assert p.scenarios[1].left_out.stored.bytes == allocated(a, old)
    assert group(p, "all").files == 6 and all(a.file(f).exists() for f in (old, new, both, mixed, note, page))


def test_a_scenario_is_cut_to_the_part_that_was_asked_for(archive):
    """A file that a record outside of it uses stays, also one of another source or of another time."""
    one, two, three = b"1", b"22", b"333"
    a = archive(item(FRAME, "f1", -30, one, two, three), item(FRAME, "f2", -90, two), item(NOTE, "n1", -30, three, role="attachment"))
    assert left_out(ask(a, keep=[at(0)]))[-1] == ("everything_since", 3, 3, 6)
    assert left_out(ask(a, source=SCREEN, keep=[at(0)]))[-1] == ("everything_since", 2, 2, 3)                  # the note is not in it, and keeps its file
    assert left_out(ask(a, source=SCREEN, start=at(-40), keep=[at(0)]))[-1] == ("everything_since", 1, 1, 1)
    assert left_out(ask(a, start=at(-40), keep=[at(-50)]))[-1] == ("everything_since", 0, 0, 0)               # before the part, and after it
    assert left_out(ask(a, start=at(-40), end=at(-20), keep=[at(0)])) == left_out(ask(a, start=at(-40), end=at(-20), keep=[at(-20)]))


OLD, NEW = b"12345678", b"abc"
STATEMENTS = [said(reach_ms=T - 8 * H, ranges=[{"from_ms": T - 8 * H, "to_ms": T}], **more) for more in ({}, dict(gaps=[{**GAP, "state": "lost", "n": 1}]))]


@pytest.mark.parametrize("current,older,files", [
    (dict(versions=[[(OLD, "original")], [(NEW, "original")]]), 1, (OLD, NEW)),      # it changed: the source has the new bytes at most
    (dict(versions=[[(OLD, "original")], []], gone=True), 0, (OLD,)),                # it was deleted there
    (dict(versions=[[(OLD, "original")]]), 1, (OLD,)),                               # it may lie in what was lost, or not
], ids=["changed", "deleted", "unchanged"])
def test_what_a_source_states_is_about_no_file(archive, current, older, files):
    """How far back a source goes proves nothing about certain bytes. So no number depends on it, and none says what could be fetched again."""
    a = archive(item(FRAME, "f1", -3, **current))

    def told(cursor) -> tuple[dict, retention.Again]:
        a.cursors = {SCREEN: cursor}
        p = ask(a, keep=[at(0)])
        assert left_out(p)[-1] == ("everything_since", older, len(files), len(b"".join(files)))
        assert p.scenarios[-1].left_out.stored.bytes == allocated(a, *files)
        out = p.model_dump()
        out["coverage"]["items"][0].pop("scans")
        out["usage"][0].pop("again")
        return out, usage(p, FRAME).again
    silent, unknown = told(None)
    assert (unknown.state, unknown.since) == ("unknown", None)
    for entry, loss in zip(STATEMENTS, (False, True), strict=True):
        numbers, again = told({"a": entry})
        assert numbers == silent and (again.state, again.since, again.loss_stated) == ("stated", at(-8), loss)
    assert silent["scenarios"][-1].keys() == {"name", "since", "older_records", "left_out"}


def test_files_that_are_still_used_are_not_left_out(archive):
    """The control: both versions of the older item are in use elsewhere."""
    a = archive(item(FRAME, "f1", -3, versions=[[(OLD, "original")], [(NEW, "original")]]), item(FRAME, "f2", 1, OLD, NEW), cursors={SCREEN: {"a": STATEMENTS[0]}})
    assert left_out(ask(a, keep=[at(0)]))[-1] == ("everything_since", 1, 0, 0)


# ───────────── nothing about the rest ─────────────

def test_nothing_shows_that_a_hidden_source_exists(archive):
    """It holds the same file, lies in the same batch, and would keep the file in every scenario."""
    media = b"m" * 5000
    a = archive(item(FRAME, "f1", -30, media), item(NOTE, "n1", -3, b"own", role="attachment"), cursors={SCREEN: {"a": said()}})
    asked = [{}, dict(keep=[at(-10), at(0)]), dict(source=SCREEN, keep=[at(0)]), dict(start=at(-40), end=at(-20)), dict(kinds=["example.secret"])]
    alone = [ask(a, **q).model_dump_json() for q in asked]
    hidden = [item((HIDDEN, "example.secret"), f"h{n}", -30, media, b"secret", batch="b1") for n in range(9)]
    a.items += hidden
    a.deliver(*hidden)
    a.cursors[HIDDEN] = {"a": said(kind="example.secret")}
    for decisions in (OPEN, {**OPEN, (HIDDEN, ACCESS, DEVICE): (DENY, None)}, {**OPEN, (HIDDEN, ACCESS, ANY): (REVOKE, None)}, {**OPEN, (HIDDEN, ACCESS, DEVICE): (ALLOW, NOW)}):
        a.rules = Rules(NOW, decisions, {})
        assert [ask(a, **q).model_dump_json() for q in asked] == alone
        refused = []
        for source in (HIDDEN, "mac:never-seen"):
            with pytest.raises(ValueError) as e:
                ask(a, source=source)
            refused.append(str(e.value))
        assert refused[0] == refused[1] and "mac:" not in refused[0]
    a.rules = Rules(NOW, {**OPEN, (HIDDEN, ACCESS, DEVICE): (ALLOW, None)}, {})                                 # the control: once it may be read, all of it shows
    p = ask(a, keep=[at(-10)])
    assert group(p, "all").references == 2 + 18 and left_out(p)[1] == ("screen_and_tool_since", 1, 0, 0)


def test_the_limits_are_stated_whether_or_not_they_apply(archive):
    a = archive()
    empty = ask(a)
    a.items.append(item(FRAME, "f1", -1))
    assert empty.notes == ask(a).notes == retention.NOTES and empty.batches.stored == ask(a).batches.stored
    assert (empty.usage, empty.batches.batches, group(empty, "all").files) == ([], 0, 0)


# ───────────── until it is handed over ─────────────

def deny(a: Archive) -> None:
    a.rules = Rules(NOW, {**a.rules.decisions, (SCREEN, ACCESS, ANY): (DENY, None)}, {})


def analyze(a: Archive) -> None:
    a.rules = Rules(NOW, {**a.rules.decisions, (ANY, ANALYZE, HERE): (REVOKE, None)}, {})


@pytest.mark.parametrize("then", [deny, analyze, lambda a: setattr(a, "erased", True), lambda a: setattr(a, "revoked", True)],
                         ids=["denied", "analysis withdrawn", "erased", "device revoked"])
def test_a_change_meanwhile_withholds_the_preview(archive, then):
    a = archive(item(FRAME, "f1", -1, b"x"))
    assert ask(a).usage                                           # the control
    a.then = lambda: then(a)
    with pytest.raises(ValueError) as e:
        ask(a)
    assert SCREEN not in str(e.value) and "eras" not in str(e.value)


def two_and_a_hidden_one(archive, **decisions) -> Archive:
    """The preview is about SCREEN. NOTES may be read and uses the same file, so what only SCREEN uses rests on it, too. HIDDEN may not be read."""
    shared = b"shared"
    return archive(item(FRAME, "f1", -30, shared), item(NOTE, "n1", -30, shared, role="attachment"), item((HIDDEN, "example.secret"), "h1", -30, shared),
                   cursors={SCREEN: {"a": said()}}, **decisions)


ABOUT = dict(source=SCREEN, keep=[at(0)])
LAN = "lan:example"


@pytest.mark.parametrize("source,activity,party,given", [
    (SCREEN, ACCESS, DEVICE, False), (SCREEN, ANALYZE, HERE, False), (SCREEN, COLLECT, HERE, False), (SCREEN, RETAIN, HERE, False),
    (NOTES, ACCESS, DEVICE, False),                               # it keeps the file in every scenario
    (NOTES, ANALYZE, HERE, False),                                # a summary can be written from both
    (NOTES, COLLECT, HERE, True), (NOTES, RETAIN, HERE, True),    # whether it is collected is not told here
    (SCREEN, ANALYZE, LAN, True),                                 # the model on this machine still may
    (HIDDEN, ACCESS, "dev_b", True), (HIDDEN, ANALYZE, HERE, True), (HIDDEN, COLLECT, HERE, True), (HIDDEN, RETAIN, HERE, True),
])
def test_an_approval_that_runs_out_meanwhile_withholds_what_rests_on_it(archive, source, activity, party, given):
    """Only the clock moves. The decisions are the same before and after."""
    a = two_and_a_hidden_one(archive, decisions={**OPEN, (source, activity, party): (ALLOW, NOW + timedelta(hours=1))})
    control = ask(a, **ABOUT)
    assert {d.name: d.rows for d in control.derived}["chunks"] == 3 and control.coverage.items[0].collecting is True and usage(control, FRAME).again.state == "stated"
    assert left_out(control)[-1] == ("everything_since", 1, 0, 0)

    def passes(**time) -> None:
        a.then = lambda: setattr(a, "rules", Rules(NOW + timedelta(**time), a.rules.decisions, {}))
    passes(minutes=59)
    assert ask(a, **ABOUT) == control                             # it still holds
    a.rules = Rules(NOW, a.rules.decisions, {})
    passes(hours=1)
    if given:
        assert ask(a, **ABOUT) == control
        return
    with pytest.raises(ValueError) as e:
        ask(a, **ABOUT)
    assert str(e.value) == retention.CHANGED and not [x for x in (SCREEN, NOTES, HIDDEN, activity) if x in str(e.value)]
    if (source, activity) != (SCREEN, ACCESS):                    # the next one starts from what is allowed then, and says so
        after = ask(a, **ABOUT)
        assert {d.name: d.rows for d in after.derived}["chunks"] == (None if (source, activity) == (SCREEN, ANALYZE) else 3)
        assert (after.coverage.items[0].collecting, usage(after, FRAME).again.state) == ((False, "not_now") if activity in (COLLECT, RETAIN) else (True, "stated"))
        assert left_out(after)[-1] == ("everything_since", 1, *((1, 6) if activity == ACCESS else (0, 0)))


@pytest.mark.parametrize("decision,given", [
    ({(HIDDEN, ACCESS, DEVICE): (DENY, None)}, True), ({(HIDDEN, COLLECT, HERE): (REVOKE, None)}, True), ({(NOTES, COLLECT, HERE): (REVOKE, None)}, True),
    ({(SCREEN, ANALYZE, HERE): (ALLOW, None)}, True),             # as before, now by its name
    ({(SCREEN, ANALYZE, HERE): (REVOKE, None), (SCREEN, ANALYZE, LAN): (ALLOW, None), (SCREEN, DISCLOSE, LAN): (ALLOW, None)}, True),      # a model may, only elsewhere
    ({(SCREEN, ANALYZE, HERE): (REVOKE, None), (SCREEN, ANALYZE, LAN): (ALLOW, None)}, False),      # it may not leave for there, so none may
    ({(SCREEN, COLLECT, HERE): (REVOKE, None)}, False), ({(SCREEN, RETAIN, ANY): (DENY, None)}, False), ({(NOTES, ACCESS, ANY): (DENY, None)}, False),
])
def test_a_decision_meanwhile_counts_by_what_it_changes_here(archive, decision, given):
    a = two_and_a_hidden_one(archive)
    control = ask(a, **ABOUT)
    a.then = lambda: setattr(a, "rules", Rules(NOW, {**OPEN, **decision}, {}))
    if given:
        assert ask(a, **ABOUT) == control
    else:
        with pytest.raises(ValueError, match="run it again"):
            ask(a, **ABOUT)


def test_a_restriction_that_was_there_before_withholds_nothing(archive):
    """Analysis had run out, and the source was no longer collected, before anything was counted. Both are said, and the rest is told."""
    a = two_and_a_hidden_one(archive, decisions={**OPEN, (SCREEN, ANALYZE, HERE): (ALLOW, NOW), (SCREEN, COLLECT, HERE): (REVOKE, None)})
    a.then = lambda: setattr(a, "rules", Rules(NOW + timedelta(hours=2), a.rules.decisions, {}))
    p = ask(a, **ABOUT)
    assert {d.name: d.rows for d in p.derived}["chunks"] is None and usage(p, FRAME).again.state == "not_now" and group(p, "all").files == 1


def test_it_only_reads(archive):
    a = archive(item(FRAME, "f1", -30, b"x"), item(NOTE, "n1", -1, b"y"), cursors={SCREEN: {"a": said()}})
    files = lambda: sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in a.store.root.rglob("*"))      # noqa: E731
    before, a.asked = files(), []
    ask(a, keep=[at(0)])
    assert files() == before
    assert a.asked[:2] == ["BEGIN", "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"] and a.asked.count("BEGIN") == 2
    count, (ledger, device, *last) = a.asked[:a.asked.index("BEGIN", 1)], a.asked[a.asked.index("BEGIN", 1) + 1:]
    assert not [sql for sql in count if "FOR SHARE" in sql or "pg_advisory" in sql]                             # the count holds nothing
    assert "pg_advisory_xact_lock_shared" in ledger and re.search("FROM devices .* FOR SHARE$", device) and last[0] == "load the decisions"      # the final decision holds both first
    for sql in a.asked:
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|TRUNCATE|CREATE|DROP|ALTER)\b", sql)
    source = Path(retention.__file__).read_text(encoding="utf-8")
    assert not re.search(r"\.(unlink|delete|put_\w+|link_file|execute_plan|write_\w+|mkdir)\(|erase\.(plan|execute|finish_files|sweep\w*|drop\w*)", source)


# ───────────── shared definitions ─────────────

def test_the_same_items_and_files_count_as_in_the_coverage_report():
    """Both modules add their questions to one selection, by its name. None of the questions chooses items or files on its own."""
    assert re.findall(r"\b(\w+)(?:\([^)]*\))? AS \(SELECT", coverage.SELECTED) == ["p", "i", "f"] and coverage.SELECTED.count("%s") == 4
    for sql, args in ((coverage._COUNTED, 5), (retention._USES, 4), (retention._LINES, 4), (retention._ORIGINALS, 7)):
        question = sql.removeprefix(coverage.SELECTED)
        assert question != sql and question.startswith(" SELECT ") and sql.count("%s") == args and sql.count("(") == sql.count(")")
        assert not re.search(r"\bblobs\b|DISTINCT ON|tstzrange", question)
    assert "coverage._" not in Path(retention.__file__).read_text(encoding="utf-8")
    assert retention._ROWS.count("%s") == len((*retention.DERIVED, *retention.BY_MODEL))


def test_the_derived_tables_are_the_ones_with_a_scoped_view():
    """A new one in the views (sql/036) has to be counted, too. The rest there are records, their files, and what names no source."""
    views = {*authorization.SCOPED} - {"records", "record_blobs", "blobs", "sources", "projection_errors", "chat_conversations", "chat_turns", "chat_reminders", "name_lines"}
    assert {*retention.DERIVED, *retention.BY_MODEL} == views
    text = (ROOT / "local_helper/sql/036_authorizations.sql").read_text(encoding="utf-8")
    assert all(re.search(rf"\b{t}\b", text) for t in views)


def test_no_tool_and_no_route_gives_it():
    assert not [t.name for t in archive_tools.tools(None) if "retention" in t.name]
    for name in ("api.py", "archive_tools.py", "mcp_server.py", "mcp_tools.py", "tool_api.py", "local_tools.py"):
        assert "retention" not in (ROOT / "local_helper" / name).read_text(encoding="utf-8"), name


# ───────────── the command ─────────────

@pytest.fixture()
def command(archive, monkeypatch, capsys):
    def start(*items: Item, **over):
        a = archive(*items, **over)
        a.close = lambda: None
        monkeypatch.setattr(cli, "make_pool", lambda dsn, max_size: a)
        monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls: Settings(dsn="postgresql://none.invalid/none", blob_dir=str(a.store.root))))

        def run(*args: str) -> tuple[int, str, str]:
            code = cli.main(["retention", *args])
            return code, *capsys.readouterr()
        return a, run
    return start


def test_the_command(command):
    a, run = command(item(FRAME, "f1", -30, b"x"), item(FRAME, "f2", -1, b"yy"), item(NOTE, "n1", -1))
    code, out, _ = run("--device", DEVICE, "--source", SCREEN, "--kind", "screen.frame", "--from", at(-40).isoformat(), "--to", at(1).isoformat(),
                       "--keep-since", at(-10).isoformat(), "--keep-since", at(0).isoformat())
    got = json.loads(out)
    assert code == 0 and [(s["name"], s["left_out"]["recorded_bytes"]) for s in got["scenarios"]] == [
        ("keep_everything", 0), ("screen_and_tool_since", 1), ("everything_since", 1), ("screen_and_tool_since", 3), ("everything_since", 3)]
    assert got["groups"][-1]["files"] == 2 and got["coverage"].keys() == set(coverage.Report.model_fields)
    assert json.loads(run("--device", DEVICE)[1])["scenarios"][0]["name"] == "keep_everything"


@pytest.mark.parametrize("args", [("--device", "dev_none"), ("--device", DEVICE, "--source", HIDDEN), ("--device", DEVICE, "--from", "2026-12-09", "--to", "2026-12-08"),
                                  ("--device", DEVICE, "--keep-since", "soon")])
def test_the_command_refuses(command, args):
    _, run = command(item(FRAME, "f1", -1, b"x"))
    code, out, err = run(*args)
    assert code == 1 and out == "" and err.strip() and "Traceback" not in err and HIDDEN not in err


def test_the_command_does_not_make_a_store(command):
    a, run = command(item(FRAME, "f1", -1, b"x"))
    (a.store.root / "tmp").rmdir()
    code, out, err = run("--device", DEVICE)
    assert (code, out) == (1, "") and "nothing was measured" in err and not (a.store.root / "tmp").exists()


@pytest.mark.parametrize("when", ["before it is opened", "after it was opened"])
def test_the_command_makes_nothing_if_the_store_goes_away_meanwhile(command, monkeypatch, tmp_path, when):
    """Its empty tmp/ is moved at the last moment. It is not made again, and what cannot be found then is not missing."""
    a, run = command(item(FRAME, "f1", -1, b"x"))
    a.file(b"x").unlink()
    assert run("--device", DEVICE)[0] == 0                        # the control: the store is there, and one file is lacking
    where, name = (BlobStore, "__init__") if when.startswith("before") else (retention, "run")
    real, tmp = getattr(where, name), a.store.root / "tmp"

    def late(*args, **kw):
        tmp.rename(tmp_path / "moved")
        return real(*args, **kw)
    monkeypatch.setattr(where, name, late)
    before = sorted(a.store.root.rglob("*"))
    code, out, err = run("--device", DEVICE)
    assert (code, out) == (1, "") and "nothing was measured" in err and str(tmp_path) not in err
    assert sorted(a.store.root.rglob("*")) == [p for p in before if p != tmp]


def test_only_a_store_that_is_opened_to_write_is_completed(tmp_path):
    with pytest.raises(OSError):
        BlobStore(str(tmp_path / "none"), create=False)
    with pytest.raises(OSError):
        BlobStore(str(tmp_path), create=False)
    assert not list(tmp_path.iterdir())
    BlobStore(str(tmp_path))                                      # as every other caller opens it
    assert [p.name for p in tmp_path.iterdir()] == ["tmp"] and BlobStore(str(tmp_path), create=False).size(blob_key("0" * 64)) is None


def test_a_device_has_to_be_named(command, capsys):
    _, run = command(item(FRAME, "f1", -1, b"x"))
    with pytest.raises(SystemExit):
        run()
    assert "--device" in capsys.readouterr().err
