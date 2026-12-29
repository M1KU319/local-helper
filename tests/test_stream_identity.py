"""collectors/streams.py and the conditional bookmark without a database. All data is invented.

Real: the client, the batch parser, what decides whether a bookmark may be replaced (ingest.check_bookmarks, bookmark_version), the owner's confirmation
(ingest.confirmed, unbound), the decisions (authorization.Rules), the version rules (ingest.History), the erasure window (erase.Scope.holds), SQLite libraries.
Faked: storage, in memory. That the check, the records and the bookmark are one transaction is shown in tests/test_stream_identity_ledger.py,
which runs the same browser against the real service and a test database.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_stream_identity.py"""

from __future__ import annotations

import ast
import decimal
import hashlib
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest

from collectors import imap_mail, screenpipe, streams
from collectors.drain import NotNow
from collectors.streams import Found, Pending, before_reading, open_stream
from local_helper import ingest, query
from local_helper.authorization import ACCESS, ALLOW, ANY, COLLECT, DENY, DISCLOSE, HERE, RETAIN, REVOKE, Rules
from local_helper.client import Client, UploadError, bookmark_version, saved_bookmark
from local_helper.erase import Scope
from local_helper.ingest import CLAIMS, CONDITIONAL, CONFIRMED

DAY, T = "2026-12-09", 1796810400000
SOURCE, OTHER = "mac-a:browser:account-1", "mac-a:browser:account-2"
ROOT = Path(__file__).parents[1]


# ───────────── an invented browser: one library per account, two tables that number their rows from 1 ─────────────

def library(path: Path, born: str | None, *visits: str, marks: tuple = (), t: int = T, label: str = "Ada") -> Path:
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE meta (born, label)")                  # label: the name the browser shows for the account
    db.execute("INSERT INTO meta VALUES (?, ?)", (born, label))
    for table, titles in (("history", visits), ("bookmarks", marks)):
        db.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY AUTOINCREMENT, t, title)")
        db.executemany(f"INSERT INTO {table} (t, title) VALUES (?, ?)", [(t + i * 60_000, x) for i, x in enumerate(titles)])
    db.commit()
    db.close()
    return path


def sql(path: Path, *statements: str) -> None:
    db = sqlite3.connect(path)
    for s in statements:
        db.execute(s)
    db.commit()
    db.close()


def collect(client: Client, path: Path, source: str = SOURCE, stream: str = "history", *, account: str | None = "account-1",
            meanwhile=lambda: None, page: int = -1, every: bool = False, land: bool = False, before: str | None = None) -> dict:
    """A small collector: opens the stream, reads what follows the position, delivers it. `meanwhile` runs between the two.
    page: at most so many rows, as if the run was interrupted there. every: the position also proves every row before it, not only the one it stands on.
    land: the page ends where the library was left before, if it would run past that. before: see `from_a_copy`."""
    db = sqlite3.connect(path)
    try:
        def seen(n: int) -> str:
            return hashlib.sha256(repr(db.execute(f"SELECT id, t FROM {stream} WHERE id <= ? ORDER BY id", (n,)).fetchall()).encode()).hexdigest()

        def ids_hold(state: dict) -> bool | None:
            if "id" not in state:
                return True
            if "seen" in state:
                return seen(state["id"]) == state["seen"]
            row = db.execute(f"SELECT t FROM {stream} WHERE id = ?", (state["id"],)).fetchone()
            return None if row is None else row[0] == state["t"]

        born = db.execute("SELECT born FROM meta").fetchone()[0]
        s = open_stream(client, source, stream, Found(account, born, ids_hold), DAY, before=before)
        done = s.state.get("id", 0)
        rows = db.execute(f"SELECT id, t, title FROM {stream} WHERE id > ? ORDER BY id LIMIT ?", (done, page)).fetchall()
        if land and (stops := [p["id"] for p in s.unreached if p["id"] > done]):
            rows = [r for r in rows if r[0] <= min(stops)]
        meanwhile()
        records = [{"source": source, "kind": f"browser.{stream}", "ext_id": s.ext_id(i), "t_event_ms": t, "t_captured_ms": t,
                    "payload": {"title": title}} for i, t, title in rows]
        state = {k: v for k, v in s.state.items() if k != "down"} | ({"id": rows[-1][0], "t": rows[-1][1]} if rows else {})
        if every and "id" in state:
            state["seen"] = seen(state["id"])
        return s.save(records, state)
    finally:
        db.close()


def from_a_copy(client: Client, path: Path, copying=lambda: None, source: str = SOURCE, stream: str = "history") -> dict:
    """A collector that copies its source before it opens the stream. `copying` runs when the copy has its last row, and the stream is not open yet."""
    before = before_reading(client, source, stream)
    copy = Path(shutil.copy(path, path.with_suffix(".copy")))
    copying()
    return collect(client, copy, source, stream, before=before)


def start(confirm, client: Client, path: Path, *args, outside: tuple = (), **over) -> dict:
    """The run asks, the owner confirms exactly that question, the next run delivers. confirm: the owner's command."""
    with pytest.raises(Pending) as e:
        collect(client, path, *args, **over)
    confirm(*e.value.ask, outside=outside)
    return collect(client, path, *args, **over)


def item(born: str, native: int, stream: str = "history") -> tuple[str, str]:
    """The kind and ext_id of a row: the library and the stream it belongs to are part of it."""
    digest = lambda text: hashlib.sha256(text.encode()).hexdigest()[:16]
    return f"browser.{stream}", f"{digest(json.dumps([digest(born), stream]))}:{native}"


# ───────────── storage in memory ─────────────

class Ledger:
    def __init__(self) -> None:
        self.cursors: dict[str, object] = {}
        self.received: set[str] = set()
        self.rows: dict[tuple, list] = {}               # identity → [Said, payload] of each stored version
        self.receipts: dict[str, dict] = {}
        self.erased: list[Scope] = []
        self.files: set[str] = set()
        self.decisions = {(ANY, a, HERE): (ALLOW, None) for a in (COLLECT, RETAIN)}
        self.old = False                                # a server from before the conditional bookmark
        self.fails = False                              # the transaction is rolled back
        self.puts, self.sent, self.n, self.before_put = 0, 0, 0, None

    @property
    def rules(self) -> Rules:
        return Rules(datetime.now(timezone.utc), self.decisions, {})

    def client(self, token: str = "device-a") -> Client:
        return Client(token=token, http=httpx.Client(base_url="http://ledger.invalid", transport=httpx.MockTransport(self.answer)))

    def confirm(self, source: str, stream: str, claim: str, code: str, outside: tuple = ()) -> None:
        """What ingest.confirm does, without its database."""
        if (claim == "new-source") == (source in self.received):
            raise ValueError("known, or never received")
        if claim == "new-source" and (left := set(ingest.unbound(source, [s.source for s in self.erased if s.source], self.rules)) - set(outside)):
            raise ValueError(f"limited to {sorted(left)}")
        self.cursors[source] = ingest.confirmed(self.cursors.get(source), stream, claim, code)

    def answer(self, request: httpx.Request) -> httpx.Response:
        path, device = request.url.path, request.headers["authorization"].removeprefix("Bearer ")
        if path == "/v1/exchange":
            asked = json.loads(request.content)["sources"]
            denied = self.rules.storing(asked) + self.rules.closed(asked, device)
            told = [s for s in asked if s not in {r.source for r in denied}]
            return httpx.Response(200, json={
                "sources": {s: {"cursor": self.cursors[s], "last_received": DAY if s in self.received else None} if s in told and s in self.cursors else None for s in asked},
                "denied": [vars(r) for r in denied], **({} if self.old else {"if_cursors": {s: ingest.bookmark_version(self.cursors, s) for s in told}})})
        if path == "/v1/blobs/held":
            asked = json.loads(request.content)["sha256"]
            return httpx.Response(200, json={"held": [s for s in asked if s in self.files], "missing": [s for s in asked if s not in self.files]})
        if path.startswith("/v1/blobs/"):
            self.sent += 1
            self.files.add(ingest.sha256_hex(request.content))
            return httpx.Response(201, json={"status": "stored"})
        assert request.method == "PUT" and path.startswith("/v1/batches/sha256:")
        if hook := self.before_put:
            self.before_put = None
            hook()
        self.puts += 1
        try:
            return self.accept(request.content, device)
        except ingest.BatchError as e:
            return httpx.Response(422, json={"error": "bad_batch", "detail": str(e), "bad": e.bad})

    def accept(self, raw: bytes, device: str) -> httpx.Response:
        sha = ingest.sha256_hex(raw)
        if sha in self.receipts:
            return httpx.Response(200, json={**self.receipts[sha], "status": "duplicate"})
        if self.old and json.loads(ingest._decompress(raw, None)[0].split(b"\n")[0])["local_helper_batch"] != 1:
            raise ingest.BatchError("第 1 行：批次头：local_helper_batch 只认 1")        # what the version before this change answers
        batch = ingest.parse_batch(raw, 1 << 20, ingest._from_outside)
        cursors, shas = batch.header.get("cursors", {}), {b["sha256"] for r in batch.records for b in r["blobs"]}
        if denied := self.rules.storing({r["source"] for r in batch.records} | set(cursors)) + self.rules.closed(cursors, device):
            return httpx.Response(403, json={"error": "not_authorized", "denied": [vars(r) for r in denied]})
        try:
            ingest.check_bookmarks(batch.header, {s: self.cursors[s] for s in cursors if s in self.cursors})
        except ingest.BookmarkChanged as e:
            self.files -= shas
            return httpx.Response(409, json={"error": e.error, "sources": e.sources})
        if missing := shas - self.files:
            return httpx.Response(409, json={"error": "missing_blobs", "missing": sorted(missing)})
        if self.fails:
            return httpx.Response(500, json={"detail": "接口出错，原因在 data/logs/api.log"})
        out = {"status": "stored", "records": len(batch.records), "new": 0, "same": 0, "refused": 0}
        for r in batch.records:
            self.cursors.setdefault(r["source"], None)
            out[self.store(r)] += 1
        self.received |= {r["source"] for r in batch.records} | set(cursors)
        self.cursors |= json.loads(json.dumps(cursors))
        self.receipts[sha] = out
        return httpx.Response(200, json=out)

    def store(self, r: dict) -> str:
        if any(s.holds(r["source"], r["t_event"], r["t_event"]) for s in self.erased):
            return "refused"
        versions = self.rows.setdefault(ingest.identity(r), [])
        self.n += 1
        content = ingest.sha256_hex(ingest.canonical([r["payload"], r["gone"], str(r["t_event"])]))
        said = ingest.Said(r["t_captured"], self.n, content, self.n, "", "")
        noted, _ = ingest.History([v[0] for v in versions]).add(said, lambda: self.n)
        if noted and said.own:
            versions.append([said, r["payload"]])
            return "new"
        return "same"

    def items(self, source: str = SOURCE) -> dict[tuple[str, str], list[str]]:
        """Every item of a source by kind and ext_id, with the title of each of its versions."""
        return {(k, x): [p["title"] for _, p in versions] for (s, k, x), versions in self.rows.items() if s == source and versions}

    def erase(self, source: str) -> None:
        """The owner erases the first minute, limited to this source."""
        at = datetime.fromtimestamp(T / 1000, timezone.utc)
        self.erased.append(Scope(at, at.replace(second=at.second + 1), source=source, now=datetime.now(timezone.utc)))
        self.rows = {k: v for k, v in self.rows.items() if k[0] != source or v[0][0].t != at}


@pytest.fixture()
def ledger() -> Ledger:
    return Ledger()


def counts(receipt: dict) -> tuple:
    return receipt["new"], receipt["same"], receipt["refused"]


def at(ledger: Ledger) -> dict[str, dict[str, int]]:
    """The position of every stream of every source."""
    return {s: {k: v["id"] for k, v in cursor.items()} for s, cursor in ledger.cursors.items()}


def snapshot(ledger: Ledger) -> tuple:
    return json.loads(json.dumps(ledger.cursors)), {s: ledger.items(s) for s in {k[0] for k in ledger.rows}}


def pending(ledger: Ledger, client: Client, path: Path, why: str, *, told: bool = False, claim: str | None = None, **over) -> tuple | None:
    """The run stops with this reason. Nothing is stored and no position moves. told: the stream's own entry says so in `down`.
    claim: what the owner is asked to confirm, None: nothing can be confirmed. Returns the question."""
    source, stream = over.get("source", SOURCE), over.get("stream", "history")
    cursors, rows = snapshot(ledger)
    with pytest.raises(Pending, match=why) as e:
        collect(client, path, **over)
    ask = e.value.ask
    assert ask == (None if claim is None else (source, stream, claim, ask[3])) and ("local-helper confirm" in str(e.value)) == (claim is not None)
    after, held = snapshot(ledger)
    if told:
        down = after[source][stream].pop("down")
        cursors[source][stream].pop("down", None)
        assert down["day"] == DAY and why in down["why"] and (claim is None or ask[3] in down["why"])
        assert any(why in line for line in query.bookmark(ledger.cursors[source])[0])       # /v1/status shows it
    assert after == cursors and held == rows
    return ask


def before_the_batch(ledger: Ledger, do) -> dict:
    """For collect: `do` runs after the stream was read and before its batch arrives."""
    return {"meanwhile": lambda: setattr(ledger, "before_put", do)}


def clear(client: Client, source: str = SOURCE) -> None:
    """The deliberate reset: the whole bookmark, on condition that it is still the one just read."""
    client.upload([], cursors={source: None}, if_cursors={source: bookmark_version(client.exchange([source]), source)})


# ───────────── two accounts, two streams, a new library ─────────────

def test_two_accounts_and_two_streams_keep_their_own_progress(ledger, tmp_path):
    """Four streams whose rows all have the ids 1, 2, …, in libraries created at the same moment."""
    c, born = ledger.client(), "2026-01-01"
    one = library(tmp_path / "one", born, "a1", "a2", "a3", marks=("m1",))
    two = library(tmp_path / "two", born, "b1", marks=("n1", "n2"))
    assert counts(start(ledger.confirm, c, one)) == (3, 0, 0)
    assert counts(collect(c, one, stream="bookmarks")) == (1, 0, 0)               # same source, device and account: nothing to ask
    assert counts(start(ledger.confirm, c, two, OTHER, account="account-2")) == (1, 0, 0)
    assert counts(collect(c, two, OTHER, "bookmarks", account="account-2")) == (2, 0, 0)

    assert at(ledger) == {SOURCE: {"history": 3, "bookmarks": 1}, OTHER: {"history": 1, "bookmarks": 2}}
    assert ledger.items(SOURCE) == {item(born, 1): ["a1"], item(born, 2): ["a2"], item(born, 3): ["a3"], item(born, 1, "bookmarks"): ["m1"]}
    assert ledger.items(OTHER) == {item(born, 1): ["b1"], item(born, 1, "bookmarks"): ["n1"], item(born, 2, "bookmarks"): ["n2"]}

    sql(two, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'b2')")
    assert counts(collect(c, two, OTHER, account="account-2")) == (1, 0, 0)
    assert at(ledger) == {SOURCE: {"history": 3, "bookmarks": 1}, OTHER: {"history": 2, "bookmarks": 2}}


def test_a_new_library_with_the_same_ids_overwrites_nothing(ledger, tmp_path):
    """The case the contract could not notice: the new ids run past the position."""
    c, f = ledger.client(), tmp_path / "f"
    start(ledger.confirm, c, library(f, "2026-01-01", "old 1", "old 2", marks=("m1",)))
    collect(c, f, stream="bookmarks")
    library(f, "2026-06-01", "new 1", "new 2", "new 3", t=T + 10**9)
    assert counts(collect(c, f)) == (3, 0, 0)
    assert ledger.items() == {item("2026-01-01", 1): ["old 1"], item("2026-01-01", 2): ["old 2"], item("2026-01-01", 1, "bookmarks"): ["m1"],
                              item("2026-06-01", 1): ["new 1"], item("2026-06-01", 2): ["new 2"], item("2026-06-01", 3): ["new 3"]}
    entry = ledger.cursors[SOURCE]["history"]
    assert entry["id"] == 3 and len(entry["past"]) == 1 and entry["lost"]["n"] == 0 and "数不出来" in entry["lost"]["why"]
    assert ledger.cursors[SOURCE]["bookmarks"]["id"] == 1                          # the other stream is judged on its own run
    assert list(ledger.cursors) == [SOURCE]                                       # still one source: erasures and permission follow it


def test_items_set_aside_in_the_old_library_are_counted_as_lost(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "old 1")
    start(ledger.confirm, c, f)
    ledger.cursors[SOURCE]["history"] |= {"stuck": {"9": "why", "10": "why"}, "lost": {"n": 2, "last": 4, "why": "purged", "day": "2026-12-01"}}
    library(f, "2026-06-01", "new 1")
    collect(c, f)
    entry = ledger.cursors[SOURCE]["history"]
    assert "stuck" not in entry and (entry["lost"]["n"], entry["lost"]["last"], entry["lost"]["day"]) == (4, "10", DAY)


# ───────────── replay ─────────────

def test_replay_adds_no_version(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1", "a2")
    start(ledger.confirm, c, f)
    rows = ledger.items()
    assert counts(collect(c, f)) == (0, 0, 0)                                      # nothing after the position
    ledger.cursors[SOURCE]["history"] |= {"id": 1, "t": T}                         # an older position of the same library
    assert counts(collect(c, f)) == (0, 1, 0)
    clear(c)
    assert counts(start(ledger.confirm, c, f)) == (0, 2, 0)                        # from the start: the same library gives the same ids
    assert ledger.items() == rows


def test_an_old_library_that_returns_waits_then_replays(ledger, tmp_path):
    """A restored backup, or two libraries that take turns under one source: the second change is not followed by itself."""
    c, a, b = ledger.client(), library(tmp_path / "a", "2026-01-01", "a1", "a2"), library(tmp_path / "b", "2026-06-01", "b1")
    start(ledger.confirm, c, a)
    assert counts(collect(c, b)) == (1, 0, 0)
    rows = ledger.items()
    ledger.confirm(*pending(ledger, c, a, "以前用过的库又回来了", told=True, claim="library"))
    assert counts(collect(c, a)) == (0, 2, 0)
    assert not {"down", CONFIRMED} & set(ledger.cursors[SOURCE]["history"])        # used once
    pending(ledger, c, b, "以前用过的库又回来了", told=True, claim="library")
    assert ledger.items() == rows


def test_two_questions_need_two_answers(ledger, tmp_path):
    """Another device, and a library that was used before. The answer to one is not the answer to the other."""
    a, b = ledger.client("device-a"), ledger.client("device-b")
    old, now = library(tmp_path / "old", "2026-01-01", "a1", "a2"), library(tmp_path / "now", "2026-06-01", "b1")
    start(ledger.confirm, a, old)
    collect(a, now)
    first = pending(ledger, b, old, "另一台设备", claim="device")
    ledger.confirm(*first)
    second = pending(ledger, b, old, "以前用过的库又回来了", claim="library")
    ledger.confirm(*second[:3], first[3])
    pending(ledger, b, old, "以前用过的库又回来了", claim="library")
    ledger.confirm(*second)
    assert counts(collect(b, old)) == (0, 2, 0) and at(ledger) == {SOURCE: {"history": 2}}


# ───────────── not provable: pending ─────────────

def test_an_unknown_library_moves_nothing(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", None, "a1")
    pending(ledger, c, f, "哪一个库")                                              # never delivered: nothing is written at all
    assert ledger.puts == 0 and ledger.cursors == {}

    start(ledger.confirm, c, library(f, "2026-01-01", "a1"))
    library(f, None, "x1", "x2")
    pending(ledger, c, f, "哪一个库", told=True)
    puts = ledger.puts
    pending(ledger, c, f, "哪一个库", told=True)
    assert ledger.puts == puts                                                     # said once, so the source does not look fresh
    library(f, "2026-01-01", "a1", "a2")                                           # provable again: goes on where it stood
    assert counts(collect(c, f)) == (1, 0, 0) and "down" not in ledger.cursors[SOURCE]["history"]


@pytest.mark.parametrize("change, why", [
    (("UPDATE history SET t = t + 1 WHERE id = 2",), "编号却重新用过"),             # the same library, another row at the position
    (("DELETE FROM history WHERE id = 2",), "看不出"),                              # the row at the position is gone
], ids=["reused", "cannot tell"])
def test_ids_that_may_have_been_reused_stop_only_their_stream(ledger, tmp_path, change, why):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1", "a2", marks=("m1",))
    start(ledger.confirm, c, f)
    collect(c, f, stream="bookmarks")
    sql(f, *change, f"INSERT INTO history (t, title) VALUES ({T}, 'after')", f"INSERT INTO bookmarks (t, title) VALUES ({T}, 'm2')")
    pending(ledger, c, f, why, told=True)
    for claim in CLAIMS[1:]:                                                       # no confirmation replaces the proof
        ledger.confirm(SOURCE, "history", claim, "0" * 16)
    pending(ledger, c, f, why, told=True)
    assert counts(collect(c, f, stream="bookmarks")) == (1, 0, 0)                  # the other stream goes on
    assert at(ledger) == {SOURCE: {"history": 2, "bookmarks": 2}}
    pending(ledger, c, f, why, told=True)


def test_an_unknown_account_and_an_unmarked_position(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    pending(ledger, c, f, "哪个账户", account=None)
    for entry in ({"id": 7}, {"id": 7, "device": "x"}, 7):                         # written before this module: which library was it?
        ledger.cursors[SOURCE] = {"history": entry}
        pending(ledger, c, f, "没写是哪一个库的")
    ledger.cursors[SOURCE] = [7]
    pending(ledger, c, f, "认不出是谁的")


# ───────────── what the owner confirms ─────────────

def test_another_account_does_not_inherit_the_position(ledger, tmp_path):
    """Someone else signs in to the same profile: the same library and generation, the same token. Before, one approval covered this too."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1", "a2")
    start(ledger.confirm, c, f)
    source, stream, _, code = pending(ledger, c, f, "另一个账户", account="account-2", claim="account")
    before = json.dumps(ledger.cursors)
    for claim in ("new-stream", "device", "library"):                              # another confirmation, even with this code, is not an answer
        ledger.confirm(source, stream, claim, code)
        pending(ledger, c, f, "另一个账户", account="account-2", claim="account")
    ledger.cursors = json.loads(before)
    ledger.confirm(source, stream, "account", code)
    pending(ledger, c, f, "另一个账户", account="account-3", claim="account")       # nor is one that was given for somebody else
    ledger.confirm(*pending(ledger, c, f, "本人确认过", claim="account"))           # the account it belongs to waits as well, until the owner says it stays
    assert counts(collect(c, f)) == (0, 0, 0)
    pending(ledger, c, f, "另一个账户", account="account-2", claim="account")

    # the other account under an id of its own: from the start, and the first one keeps its position and items
    rows = ledger.items()
    assert counts(start(ledger.confirm, c, f, OTHER, account="account-2")) == (2, 0, 0)
    assert at(ledger) == {SOURCE: {"history": 2}, OTHER: {"history": 2}} and ledger.items() == rows == ledger.items(OTHER)


def test_the_upstream_gave_the_same_account_another_id(ledger, tmp_path):
    """Confirmed as the same account, it continues under the same source, with its position and what was erased."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "secret", "a2")
    start(ledger.confirm, c, f)
    ledger.erase(SOURCE)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 5}, 'secret again'), ({T + 180_000}, 'a4')")
    assert counts(start(ledger.confirm, c, f, account="account-1, new format")) == (1, 0, 1)
    assert ledger.items() == {item("2026-01-01", 2): ["a2"], item("2026-01-01", 4): ["a4"]} and at(ledger) == {SOURCE: {"history": 4}}


def test_another_device_waits_until_the_first_one_has_stopped(ledger, tmp_path):
    """A copied library has the same creation time and the same ids, and another continuation. Paired again looks the same from here."""
    a, b = ledger.client("device-a"), ledger.client("device-b")
    f, copy = library(tmp_path / "f", "2026-01-01", "a1"), library(tmp_path / "copy", "2026-01-01", "a1", "from the copy")
    start(ledger.confirm, a, f)
    first = pending(ledger, b, copy, "另一台设备", claim="device")
    pending(ledger, b, copy, "书签里没有这条流", stream="bookmarks", claim="new-stream")
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 5}, 'a2')")
    assert counts(collect(a, f)) == (1, 0, 0)                                      # the first one was still running: the answer to that question is void
    ledger.confirm(*first)
    second = pending(ledger, b, f, "另一台设备", claim="device")
    assert second != first and ledger.items() == {item("2026-01-01", 1): ["a1"], item("2026-01-01", 2): ["a2"]}

    # it has stopped, and this is the same library: goes on from the position. Now the first one is out, and its own answer was for once
    ledger.confirm(*second)
    pending(ledger, b, f, "另一台设备", account="account-2", claim="device")        # given for account-1, not for whoever signs in on that device
    assert counts(collect(b, f)) == (0, 0, 0) and at(ledger) == {SOURCE: {"history": 2}}
    third = pending(ledger, a, f, "另一台设备", claim="device")
    assert len({first, second, third}) == 3


def test_a_shown_name_changes_nothing_and_a_new_id_does_not_escape_an_erasure(ledger, tmp_path):
    """The shown name is not part of the identity. A collector that builds its source from it asks, and the answer needs a second decision."""
    c, f, renamed = ledger.client(), library(tmp_path / "f", "2026-01-01", "secret", "kept"), "mac-a:browser:new-name"
    start(ledger.confirm, c, f)
    ledger.erase(SOURCE)
    sql(f, "UPDATE meta SET label = 'Ada, new name'")
    assert counts(collect(c, f)) == (0, 0, 0)                                      # the same id: position, erasure and permission stay
    ledger.cursors[SOURCE]["history"] |= {"id": 0}
    ledger.cursors[SOURCE]["history"].pop("id")                                    # even read again from the start
    assert counts(collect(c, f)) == (0, 1, 1) and ledger.items() == {item("2026-01-01", 2): ["kept"]}

    ask, puts = pending(ledger, c, f, "接着用原来的来源编号", source=renamed, claim="new-source"), ledger.puts
    with pytest.raises(ValueError, match=SOURCE):                                  # "it is a new source" alone does not lift what is limited to another
        ledger.confirm(*ask)
    for claim in CLAIMS[1:]:
        with pytest.raises(ValueError):
            ledger.confirm(renamed, "history", claim, ask[3])
    pending(ledger, c, f, "接着用原来的来源编号", source=renamed, claim="new-source")
    assert ledger.puts == puts and renamed not in ledger.cursors and ledger.items(renamed) == {}
    assert counts(collect(c, f)) == (0, 0, 0)                                      # the old id goes on meanwhile

    # the separate decision, by name: this is another source, and what was limited to that one does not hold here
    ledger.confirm(*ask, outside=(SOURCE,))
    assert counts(collect(c, f, renamed)) == (2, 0, 0) and ledger.items() == {item("2026-01-01", 2): ["kept"]}


def test_which_limits_do_not_reach_a_new_id():
    """By name only: an erasure limited to a source, and a decision that says no there while the new id would be allowed."""
    now, lan, cloud = datetime.now(timezone.utc), "lan:model", "external:api.example.com"
    rules = lambda more: Rules(now, {(ANY, COLLECT, HERE): (ALLOW, None), (ANY, RETAIN, HERE): (ALLOW, None), (ANY, DISCLOSE, cloud): (ALLOW, None), **more}, {})
    assert ingest.unbound("s:new", [], rules({})) == [] and ingest.unbound("s:new", ["s:old", "s:new"], rules({})) == ["s:old"]
    assert ingest.unbound("s:new", [], rules({("s:old", DISCLOSE, cloud): (DENY, None)})) == ["s:old"]
    assert ingest.unbound("s:new", [], rules({("s:old", DISCLOSE, ANY): (DENY, None)})) == ["s:old"]
    assert ingest.unbound("s:new", [], rules({("s:old", RETAIN, HERE): (REVOKE, None)})) == ["s:old"]
    assert ingest.unbound("s:new", [], rules({("s:old", COLLECT, HERE): (ALLOW, now)})) == ["s:old"]                  # expired
    assert ingest.unbound("s:new", [], rules({("s:old", DISCLOSE, lan): (DENY, None)})) == []                         # not allowed for the new one either
    assert ingest.unbound("s:new", [], rules({("s:old", DISCLOSE, cloud): (DENY, None), ("s:new", DISCLOSE, ANY): (DENY, None)})) == []
    assert ingest.unbound("s:new", [], rules({("s:new", DISCLOSE, lan): (ALLOW, None), ("s:old", COLLECT, HERE): (ALLOW, None)})) == []     # nobody said no


def test_a_token_cannot_confirm(ledger, tmp_path):
    """The answer comes from the owner's command only, not from a collector, a payload or an earlier batch."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    b = ledger.client("device-b")
    start(ledger.confirm, c, f)
    ask = pending(ledger, b, f, "另一台设备", claim="device")
    entry = ledger.cursors[SOURCE]["history"]
    forged = {SOURCE: {"history": {**entry, CONFIRMED: {"device": ask[3]}}}}
    for condition in (None, {SOURCE: bookmark_version(b.exchange([SOURCE]), SOURCE)}):
        with pytest.raises(UploadError) as e:
            b.upload([], cursors=forged, if_cursors=condition)
        assert (e.value.status, [x["line"] for x in e.value.body["bad"]]) == (422, [1]) and CONFIRMED in e.value.body["detail"]
    pending(ledger, b, f, "另一台设备", claim="device")

    ledger.confirm(*ask)
    c.upload([], cursors=forged)                                                   # a writer that carries the owner's answer along unchanged is fine
    b.upload([], cursors={SOURCE: {"history": entry}}, if_cursors={SOURCE: bookmark_version(b.exchange([SOURCE]), SOURCE)})      # and so is one that drops it
    with pytest.raises(UploadError):                                               # but nobody puts it back
        c.upload([], cursors={SOURCE: {**forged[SOURCE], "other": {"id": 1}}})
    pending(ledger, b, f, "另一台设备", claim="device")


def test_only_the_command_line_confirms():
    calls = {p.relative_to(ROOT).as_posix() for folder in ("local_helper", "collectors", "examples") for p in (ROOT / folder).rglob("*.py")
             for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
             if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", None)) == "confirm" and "ingest" in ast.dump(n.func)}
    assert calls == {"local_helper/cli.py"} and (streams.CONFIRMED, streams.CONDITIONAL) == (CONFIRMED, CONDITIONAL)


# ───────────── the conditional bookmark ─────────────

def test_two_streams_of_one_token_interleave(ledger, tmp_path):
    """Each writes between the other's last look and its batch. Before, the later one put the earlier one's old position back."""
    c, born = ledger.client(), "2026-01-01"
    f = library(tmp_path / "f", born, "a1", marks=("m1",))
    start(ledger.confirm, c, f)
    collect(c, f, stream="bookmarks")
    for first, second in (("history", "bookmarks"), ("bookmarks", "history")):
        sql(f, *(f"INSERT INTO {s} (t, title) VALUES ({T + 9}, '{first} run')" for s in ("history", "bookmarks")))
        puts, n = ledger.puts, at(ledger)[SOURCE]["history"] + 1
        assert counts(collect(c, f, stream=first, meanwhile=lambda: setattr(ledger, "before_put", lambda: collect(c, f, stream=second)))) == (1, 0, 0)
        assert ledger.puts == puts + 3 and at(ledger) == {SOURCE: {"history": n, "bookmarks": n}}       # refused once, then sent again
    assert ledger.items() == {item(born, 1): ["a1"], item(born, 1, "bookmarks"): ["m1"], **{
        item(born, i, s): [f"{run} run"] for i, run in ((2, "history"), (3, "bookmarks")) for s in ("history", "bookmarks")}}


def test_two_processes_with_one_token_on_one_stream(ledger, tmp_path):
    """The later batch is refused whole: no record, no position. The first one's progress stands."""
    c, born = ledger.client(), "2026-01-01"
    f = library(tmp_path / "f", born, "a1", "a2")
    start(ledger.confirm, c, f)
    first = lambda: collect(c, f)
    for n, title, between in ((3, "before the last look", first), (4, "after the last look", lambda: setattr(ledger, "before_put", first))):
        copy = Path(shutil.copy(f, tmp_path / "copy"))
        for path, x in ((f, title), (copy, "from the copy")):
            sql(path, f"INSERT INTO history (t, title) VALUES ({T + 9}, '{x}')")
        with pytest.raises(Pending, match="别的进程"):
            collect(c, copy, meanwhile=between)
        assert at(ledger) == {SOURCE: {"history": n}} and ledger.items()[item(born, n)] == [title]
    assert "from the copy" not in str(ledger.items())


def test_two_first_writers(ledger, tmp_path):
    """Both were told that the source has no bookmark yet. One of them starts it."""
    a, b = ledger.client("device-a"), ledger.client("device-b")
    versions = [bookmark_version(c.exchange([SOURCE]), SOURCE) for c in (a, b)]
    assert versions == ["new", "new"]
    rec = lambda title: {"source": SOURCE, "kind": "browser.history", "ext_id": title, "t_event_ms": T, "t_captured_ms": T, "payload": {"title": title}}
    assert a.upload([rec("a")], cursors={SOURCE: {"history": {"id": 1}}}, if_cursors={SOURCE: versions[0]})["new"] == 1
    with pytest.raises(UploadError) as e:
        b.upload([rec("b")], cursors={SOURCE: {"history": {"id": 9}}}, if_cursors={SOURCE: versions[1]})
    assert (e.value.status, e.value.body, e.value.bookmark_changed, e.value.retryable) == (409, {"error": "bookmark_changed", "sources": [SOURCE]}, True, False)
    assert at(ledger) == {SOURCE: {"history": 1}} and ledger.items() == {("browser.history", "a"): ["a"]}

    # through streams.py: the owner's answer is for one device, so the other never becomes a second first writer
    ledger.__init__()
    f, g = library(tmp_path / "f", "2026-01-01", "a1"), library(tmp_path / "g", "2026-01-01", "a1", "from the copy")
    ledger.confirm(*pending(ledger, a, f, "没有收过", claim="new-source"))
    pending(ledger, b, g, "没有收过", claim="new-source")
    collect(a, f, meanwhile=lambda: setattr(ledger, "before_put", lambda: pending(ledger, b, g, "没有收过", claim="new-source")))
    pending(ledger, b, g, "另一台设备", claim="device")
    assert ledger.items() == {item("2026-01-01", 1): ["a1"]}


def test_a_batch_that_names_two_sources_is_refused_for_either(ledger):
    c = ledger.client()
    c.upload([], cursors={SOURCE: {"history": {"id": 1}}, OTHER: {"history": {"id": 1}}})
    asked = c.exchange([SOURCE, OTHER])["if_cursors"]
    c.upload([], cursors={OTHER: {"history": {"id": 2}}})
    with pytest.raises(UploadError) as e:
        c.upload([], cursors={SOURCE: {"history": {"id": 5}}, OTHER: {"history": {"id": 5}}}, if_cursors=asked)
    assert e.value.body["sources"] == [OTHER] and at(ledger) == {SOURCE: {"history": 1}, OTHER: {"history": 2}}


def test_a_position_cleared_after_the_last_look(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    with pytest.raises(Pending, match="别的进程"):
        collect(c, f, **before_the_batch(ledger, lambda: clear(c)))
    assert ledger.cursors == {SOURCE: None} and ledger.items() == {item("2026-01-01", 1): ["a1"]}
    assert counts(start(ledger.confirm, c, f)) == (1, 1, 0)

    versions = [ingest.bookmark_version(kept, "s") for kept in ({}, {"s": None}, {"s": {}}, {"s": {"a": 1, "b": 2}})]
    assert len(set(versions)) == 4 and ingest.bookmark_version({"s": {"b": 2, "a": 1}}, "s") == versions[3]


@pytest.mark.parametrize("mine, theirs", [
    ({"id": 1}, {"id": True}), ({"id": 1}, {"id": 1.0}), ({"id": 1}, {"id": 3}), ({"id": 1, "x": 0}, {"id": 1, "x": False}),
    ({"id": 1, "x": {"seen": [1, {"ok": 0}]}}, {"id": 1, "x": {"seen": [1, {"ok": False}]}}),
    ({"id": 1, "x": {"seen": [True]}}, {"id": 1, "x": {"seen": [1]}}), ({"id": 1, "x": None}, {"id": 1}), ({"id": 1, "x": {}}, {"id": 1, "x": {"y": None}}),
], ids=["true", "1.0", "3", "false", "nested false", "nested 1", "key dropped", "null added"])
@pytest.mark.parametrize("saved", [False, True], ids=["just opened", "saved before"])
def test_a_change_of_type_is_a_change(ledger, tmp_path, mine, theirs, saved):
    """Python says 1 == True. The server gives the bookmark another version, and here it is another writer as well."""
    c, found = ledger.client(), Found("account-1", "2026-01-01", lambda _: True)
    start(ledger.confirm, c, library(tmp_path / "f", "2026-01-01", "a1"))
    s = open_stream(c, SOURCE, "history", found, DAY)
    s.save([], mine)
    if not saved:
        s = open_stream(c, SOURCE, "history", found, DAY)
    asked = c.exchange([SOURCE])
    ours = {k: v for k, v in asked["sources"][SOURCE]["cursor"]["history"].items() if k in streams.OURS}
    c.upload([], cursors={SOURCE: {"history": {**ours, **theirs}}}, if_cursors={SOURCE: bookmark_version(asked, SOURCE)})
    assert bookmark_version(c.exchange([SOURCE]), SOURCE) != bookmark_version(asked, SOURCE)
    text, puts, rows = json.dumps(ledger.cursors), ledger.puts, ledger.items()      # as text: == would not see it here either
    rec = {"source": SOURCE, "kind": "browser.history", "ext_id": s.ext_id(2), "t_event_ms": T, "payload": {"title": "a2"}}
    with pytest.raises(Pending, match="别的进程"):
        s.save([rec], {**mine, "id": 2})
    assert (json.dumps(ledger.cursors), ledger.puts, ledger.items()) == (text, puts, rows)


@pytest.mark.parametrize("before, after", [({}, {"bookmarks": None}), ({"bookmarks": None}, {})], ids=["null written", "null removed"])
@pytest.mark.parametrize("run", [
    lambda ledger, c, f, do: collect(c, f, stream="bookmarks", **before_the_batch(ledger, do)),
    lambda ledger, c, f, do: from_a_copy(c, f, do, stream="bookmarks"),
], ids=["before the batch", "before the stream is opened"])
def test_an_entry_that_is_null_is_not_one_that_is_absent(ledger, tmp_path, before, after, run):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1", marks=("m1",))
    start(ledger.confirm, c, f)
    history, rows = ledger.cursors[SOURCE]["history"], ledger.items()

    def put(more: dict) -> None:
        """Stored, not a duplicate: the same bytes again get the first answer and change nothing."""
        asked = c.exchange([SOURCE])
        assert c.upload([], cursors={SOURCE: {"history": history, **more}}, if_cursors={SOURCE: bookmark_version(asked, SOURCE)})["status"] == "stored"
    put(before)
    with pytest.raises(Pending, match="别的进程"):
        run(ledger, c, f, lambda: put(after))
    assert ledger.cursors == {SOURCE: {"history": history, **after}} and ledger.items() == rows
    assert counts(collect(c, f, stream="bookmarks")) == (1, 0, 0) and at(ledger) == {SOURCE: {"history": 1, "bookmarks": 1}}      # the next run sees no position


def test_what_another_stream_wrote_is_merged_as_it_is(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    other = {"id": True, "x": [1.0, False, None, {"y": 0}]}
    c.upload([], cursors={SOURCE: {**ledger.cursors[SOURCE], "other": {"id": 1, "x": [1, 0]}}})
    overtake = lambda: c.upload([], cursors={SOURCE: {**ledger.cursors[SOURCE], "other": other, "empty": None}})
    assert counts(collect(c, f, **before_the_batch(ledger, overtake))) == (1, 0, 0)
    assert ledger.cursors[SOURCE]["history"]["id"] == 2 and ledger.cursors[SOURCE]["empty"] is None
    assert json.dumps(ledger.cursors[SOURCE]["other"]) == json.dumps(other)


def test_its_own_numbers_are_not_another_writer(ledger, tmp_path):
    """jsonb has no exponents and no negative zero: 1e16 comes back as an integer. It is sent like that, so the next save finds what it wrote."""
    c = ledger.client()
    start(ledger.confirm, c, library(tmp_path / "f", "2026-01-01", "a1"))
    s = open_stream(c, SOURCE, "history", Found("account-1", "2026-01-01", lambda _: True), DAY)
    for n in (1, 2):
        s.save([], {"id": n, "x": [1e16, -1.5e+300, -0.0, 1.0, 1e-05, 0.1, 12, True, None]})
    x = ledger.cursors[SOURCE]["history"]["x"]
    assert json.dumps(x) == f"[10000000000000000, -15{'0' * 299}, 0.0, 1.0, 1e-05, 0.1, 12, true, null]" and at(ledger) == {SOURCE: {"history": 2}}


def test_an_old_batch_does_not_come_back(ledger):
    c = ledger.client()
    head = lambda at, version, made=T: json.dumps({"local_helper_batch": 2, "created_ms": made, "cursors": {SOURCE: {"history": {"id": at}}},
                                                   "if_cursors": {SOURCE: version}}).encode()
    first = head(1, "new")
    assert c.put_batch(first)["status"] == "stored"
    c.put_batch(head(2, bookmark_version(c.exchange([SOURCE]), SOURCE)))
    assert c.put_batch(first)["status"] == "duplicate" and at(ledger) == {SOURCE: {"history": 2}}       # the same bytes: the first answer, nothing else
    with pytest.raises(UploadError) as e:
        c.put_batch(head(1, "new", T + 1))
    assert e.value.bookmark_changed and at(ledger) == {SOURCE: {"history": 2}}


def test_a_failure_or_a_lost_answer_is_repeated(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    before, ledger.fails = snapshot(ledger), True
    with pytest.raises(UploadError) as e:                                          # rolled back: nothing is stored, and the condition still holds
        collect(c, f)
    assert e.value.retryable and snapshot(ledger) == before
    ledger.fails = False

    real = ledger.accept

    def lost(raw: bytes, device: str) -> httpx.Response:
        assert real(raw, device).status_code == 200
        raise httpx.ReadError("the answer is lost")
    ledger.accept = lost
    with pytest.raises(httpx.ReadError):
        collect(c, f)
    ledger.accept = real
    assert counts(collect(c, f)) == (0, 0, 0) and at(ledger) == {SOURCE: {"history": 2}} and len(ledger.items()) == 2


def test_an_older_server_stops_only_these_streams(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    ledger.old, puts = True, ledger.puts
    pending(ledger, c, f, "不会按条件换书签")
    assert ledger.puts == puts                                                     # not even tried
    c.upload([], cursors={"mac:other": {"tasks": {"id": 5}}})                      # a collector that does not need it goes on
    assert ledger.cursors["mac:other"] == {"tasks": {"id": 5}}

    # replaced by the older one after the last look: it refuses the batch, because its header says 2. It never takes it and drops the condition
    ledger.old = False
    before = snapshot(ledger)
    with pytest.raises(Pending, match="不会按条件换书签"):
        collect(c, f, meanwhile=lambda: setattr(ledger, "before_put", lambda: setattr(ledger, "old", True)))
    assert snapshot(ledger) == before
    ledger.old = False
    assert counts(collect(c, f)) == (1, 0, 0) and at(ledger)[SOURCE] == {"history": 2}


def test_a_stream_that_is_always_overtaken_gives_up(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    runs = []

    def overtake() -> None:
        runs.append(1)
        c.upload([], cursors={SOURCE: {**ledger.cursors[SOURCE], "other": {"id": len(runs)}}})
        ledger.before_put = overtake
    with pytest.raises(Pending, match="每次都有别的写的"):
        collect(c, f, meanwhile=lambda: setattr(ledger, "before_put", overtake))
    ledger.before_put = None
    assert at(ledger) == {SOURCE: {"history": 1, "other": streams.TRIES}} and len(ledger.items()) == 1
    assert counts(collect(c, f)) == (1, 0, 0) and at(ledger) == {SOURCE: {"history": 2, "other": streams.TRIES}}


def test_a_file_goes_with_the_refused_batch_and_is_sent_again(ledger, tmp_path):
    c, raw = ledger.client(), b"an invented page"
    start(ledger.confirm, c, library(tmp_path / "f", "2026-01-01", "a1"))
    s = open_stream(c, SOURCE, "history", Found("account-1", "2026-01-01", lambda _: True), DAY)
    sha = hashlib.sha256(raw).hexdigest()
    rec = {"source": SOURCE, "kind": "browser.history", "ext_id": s.ext_id(2), "t_event_ms": T, "payload": {"title": "a2"}, "blobs": [{"sha256": sha}]}
    ledger.before_put = lambda: c.upload([], cursors={SOURCE: {**ledger.cursors[SOURCE], "other": {"id": 1}}})
    assert s.save([rec], {"id": 2}, {sha: (raw, "text/html")})["new"] == 1
    assert ledger.sent == 2 and ledger.files == {sha} and at(ledger) == {SOURCE: {"history": 2, "other": 1}}


def test_a_withheld_bookmark_is_not_a_first_run(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    before = snapshot(ledger)
    for key, effect in (((SOURCE, ACCESS, "device-a"), REVOKE), ((SOURCE, RETAIN, HERE), DENY)):
        ledger.decisions[key], puts = (effect, None), ledger.puts
        with pytest.raises(UploadError) as e:                                      # the end of the run, not a question the owner could confirm
            collect(c, f)
        assert (e.value.status, e.value.body["error"], e.value.body["denied"][0]["source"]) == (403, "not_authorized", SOURCE)
        assert snapshot(ledger) == before and ledger.puts == puts and SOURCE not in c.exchange([SOURCE])["if_cursors"]
        with pytest.raises(UploadError) as e:                                      # refused for the permission: whether the condition held is not told
            c.upload([], cursors={SOURCE: {}}, if_cursors={SOURCE: "guess"})
        assert e.value.status == 403
        ledger.decisions[key] = (ALLOW, None)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    assert counts(collect(c, f)) == (1, 0, 0) and at(ledger) == {SOURCE: {"history": 2}}


def test_limit_a_reset_ends_the_protection(ledger, tmp_path):
    """What is protected is written in the bookmark. After a reset an older collector can write there again: the stream notices, and does not go on from it."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    clear(c)
    c.upload([], cursors={SOURCE: {"history": {"id": 9}}})
    pending(ledger, c, f, "没写是哪一个库的")
    clear(c)
    assert counts(start(ledger.confirm, c, f)) == (0, 1, 0)


# ───────────── a copy that is older than the bookmark ─────────────

@pytest.mark.parametrize("change, misread, claim", [
    (lambda f: sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')"), "看不出", None),
    (lambda f: library(f, B, "b1"), "以前用过的库又回来了", "library"),
], ids=["the other run went on", "the other run found a new library"])
def test_a_copy_that_another_run_overtook_accuses_nobody(ledger, tmp_path, change, misread, claim):
    """The rows it lacks are not gone, and the library it shows has not come back. The owner is asked nothing, and `down` says nothing."""
    c, f, after = ledger.client(), library(tmp_path / "f", A, "a1"), []
    start(ledger.confirm, c, f)
    now = lambda: (json.dumps(ledger.cursors), ledger.puts, ledger.items())

    def other_run() -> None:
        change(f)
        assert counts(collect(c, f)) == (1, 0, 0)
        after.append(now())
    with pytest.raises(Pending, match="别的进程") as e:
        from_a_copy(c, f, other_run)
    assert e.value.ask is None and [now()] == after
    pending(ledger, c, f.with_suffix(".copy"), misread, told=True, claim=claim)     # what the same copy says if nobody asked before it was made
    assert counts(from_a_copy(c, f)) == (0, 0, 0) and "down" not in ledger.cursors[SOURCE]["history"]       # a new copy is not older


@pytest.mark.parametrize("mine, theirs", [
    ({"id": 19}, {"id": 21, "stuck": {"20": "not ready"}}), ({"offset": 692, "size": 692}, {"offset": 812, "size": 812}), ({"id": 1}, {"id": True}),
    ({"id": 1}, {"id": 1, "x": None}), ({"id": 1}, {"id": 1, "down": {"day": DAY, "why": "locked"}}),
], ids=["an item set aside", "a file that grew", "true", "null added", "only down"])
@pytest.mark.parametrize("born", ["2026-01-01", "2026-06-01", None], ids=["same library", "another library", "copy not readable"])
@pytest.mark.parametrize("unreadable", [None, "disk error"])
def test_nothing_is_concluded_when_the_entry_changed_under_the_copy(ledger, mine, theirs, born, unreadable):
    """An item that waits in `stuck` and is not in the copy would be lost, a file that is shorter than the position would be read again."""
    c = ledger.client()
    opened(ledger.confirm, c).save([], mine)
    before = before_reading(c, SOURCE, "history")
    opened(ledger.confirm, c).save([], theirs)
    text, puts = json.dumps(ledger.cursors), ledger.puts
    with pytest.raises(Pending, match="别的进程") as e:
        open_stream(c, SOURCE, "history", Found("account-1", born, lambda _: pytest.fail("the copy was compared with a newer position")), DAY, before=before,
                    unreadable=unreadable)
    assert e.value.ask is None and (json.dumps(ledger.cursors), ledger.puts) == (text, puts)
    s = open_stream(c, SOURCE, "history", Found("account-1", A, lambda _: True), DAY, before=before_reading(c, SOURCE, "history"))
    assert json.dumps(s.state) == json.dumps(theirs)


def test_a_copy_stays_good_while_only_other_streams_move(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", A, "a1", marks=("m1",))
    start(ledger.confirm, c, f)
    for n, (stream, other) in enumerate((("bookmarks", "history"), ("history", "bookmarks")), 2):      # the first time bookmarks has no position yet
        def move() -> None:
            sql(f, f"INSERT INTO {other} (t, title) VALUES ({T + 9}, 'x{n}')")
            assert counts(collect(c, f, stream=other)) == (1, 0, 0)
        if stream == "history":
            sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'y')")
        assert counts(from_a_copy(c, f, move, stream=stream)) == (1, 0, 0)
    assert at(ledger) == {SOURCE: {"history": 3, "bookmarks": 2}} and len(ledger.items()) == 5


def test_an_answer_that_arrives_while_the_source_is_copied_waits_for_the_next_run(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", A, "a1")
    ask = pending(ledger, c, f, "没有收过", claim="new-source")
    with pytest.raises(Pending, match="本人"):
        from_a_copy(c, f, lambda: ledger.confirm(*ask))
    assert ledger.cursors == {SOURCE: {"history": {CONFIRMED: {"new-source": ask[3]}}}} and ledger.items() == {}
    assert counts(from_a_copy(c, f)) == (1, 0, 0) and CONFIRMED not in ledger.cursors[SOURCE]["history"]


def test_a_source_that_cannot_go_on_is_not_copied(ledger, tmp_path):
    """An older server, a bookmark of another kind, a missing permission: known before the source is opened. Also when it changes during the copy."""
    c, f = ledger.client(), library(tmp_path / "f", A, "a1")
    start(ledger.confirm, c, f)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    good, puts, key = ledger.cursors[SOURCE], ledger.puts, (SOURCE, COLLECT, HERE)
    for spoil, repair, error, why in (
            (lambda: setattr(ledger, "old", True), lambda: setattr(ledger, "old", False), Pending, "不会按条件换书签"),
            (lambda: ledger.cursors.update({SOURCE: ["history"]}), lambda: ledger.cursors.update({SOURCE: good}), Pending, "一条流一项"),
            (lambda: ledger.decisions.update({key: (DENY, None)}), lambda: ledger.decisions.pop(key), UploadError, "not_authorized")):
        with pytest.raises(error, match=why):
            from_a_copy(c, f, spoil)
        with pytest.raises(error, match=why):
            from_a_copy(c, tmp_path / "not there")                                 # looking for it would be another error
        repair()
        assert ledger.cursors == {SOURCE: good} and ledger.puts == puts and len(ledger.items()) == 1
    assert counts(from_a_copy(c, f)) == (1, 0, 0) and at(ledger) == {SOURCE: {"history": 2}}


# ───────────── a source that cannot be read ─────────────

def unreadable(ledger: Ledger, client: Client, born: str | None, *, told: bool) -> None:
    """The read failed after this library was recognized, None: before that. The owner is asked nothing, and the entry stays as it was saved last.
    told: `down` is added, and the same reason is not written again."""
    (cursors, rows), puts = snapshot(ledger), ledger.puts
    for _ in range(2):
        with pytest.raises(Pending, match="disk error") as e:
            open_stream(client, SOURCE, "history", Found("account-1", born, lambda _: pytest.fail("nothing was read, so nothing can be compared")), DAY,
                        before=before_reading(client, SOURCE, "history"), unreadable="disk error")
        assert e.value.ask is None
    after, held = snapshot(ledger)
    if told:
        down = after[SOURCE]["history"].pop("down")
        cursors[SOURCE]["history"].pop("down", None)
        assert down["day"] == DAY and "disk error" in down["why"] and any("disk error" in line for line in query.bookmark(ledger.cursors[SOURCE])[0])
    assert (after, held) == (cursors, rows) and ledger.puts - puts <= told


def test_a_library_counts_only_when_it_was_read(ledger):
    c, old = ledger.client(), {"id": 3, "stuck": {"2": "not ready"}}
    again = lambda born: open_stream(c, SOURCE, "history", Found("account-1", born, lambda _: True), DAY)
    with pytest.raises(Pending) as e:
        again(A)
    ledger.confirm(*e.value.ask)
    for born in (A, B, None):
        unreadable(ledger, c, born, told=False)                                # nothing was ever saved: there is no position that could stand still
    again(A).save([], old)                                                      # the answer was not used up
    for born in (A, B, None):
        unreadable(ledger, c, born, told=True)
    assert {k: v for k, v in again(A).state.items() if k != "down"} == old

    s = again(B)                                                                # read: what waited in the old library is lost, and its position is kept
    assert s.state["lost"]["n"] == 1 and s.save([], {**s.state, "id": 1})["status"] == "stored"
    assert list(ledger.cursors[SOURCE]["history"]["past"].values()) == [{"id": 3}]
    with pytest.raises(Pending, match="以前用过的库又回来了") as e:
        again(A)
    ledger.confirm(*e.value.ask)
    unreadable(ledger, c, A, told=True)
    s = again(A)                                                                # the same answer still holds
    assert s.unreached == [{"id": 3}] and s.save([], {"id": 3})["status"] == "stored" and CONFIRMED not in ledger.cursors[SOURCE]["history"]


def test_an_unreadable_source_leaves_the_entry_of_another_device_alone(ledger):
    """Also when the owner has let this device go on: until it has read something, the position is the other one's."""
    a, b = ledger.client("device-a"), ledger.client("device-b")
    opened(ledger.confirm, a).save([], {"id": 3})
    unreadable(ledger, b, A, told=False)
    with pytest.raises(Pending, match="另一台设备") as e:
        open_stream(b, SOURCE, "history", Found("account-1", A, lambda _: True), DAY)
    ledger.confirm(*e.value.ask)
    for client in (a, b):                                                       # it is handed over: neither writes into it
        unreadable(ledger, client, A, told=False)
    s = open_stream(b, SOURCE, "history", Found("account-1", A, lambda _: True), DAY)
    assert s.state == {"id": 3} and s.save([], {"id": 4})["status"] == "stored"
    unreadable(ledger, b, B, told=True)


REC = {"source": SOURCE, "kind": "k", "ext_id": "1", "t_event_ms": T, "payload": {}}


@pytest.mark.parametrize("head, why", [
    ({"local_helper_batch": 1, "cursors": {"s": {}}, "if_cursors": {"s": "new"}}, "if_cursors 要和 local_helper_batch 2"),
    ({"local_helper_batch": 1, "if_cursors": None}, "if_cursors 要和 local_helper_batch 2"),
    ({"local_helper_batch": 2, "cursors": {"s": {}}}, "local_helper_batch 2 要有"),
    ({"local_helper_batch": 2}, "local_helper_batch 2 要有"),
    ({"local_helper_batch": 2, "if_cursors": {}}, "local_helper_batch 2 要有"),
    ({"local_helper_batch": 2, "cursors": {"s": {}, "t": {}}, "if_cursors": {"s": "new"}}, "local_helper_batch 2 要有"),
    ({"local_helper_batch": 2, "cursors": {"s": {}}, "if_cursors": {"s": "new", "t": "new"}}, "local_helper_batch 2 要有"),
    ({"local_helper_batch": 2, "cursors": {"s": {}}, "if_cursors": {"s": None}}, "local_helper_batch 2 要有"),
    ({"local_helper_batch": 2, "cursors": {"s": {}}, "if_cursors": ["s"]}, "local_helper_batch 2 要有"),
    ({"local_helper_batch": 2, "cursors": {"s": {}}, "if_cursors": {"s": "new"}, "if_cursor": 1}, "不认得的键：if_cursor"),
    ({"local_helper_batch": 3, "cursors": {"s": {}}}, "只认 1、2"),
    ({"local_helper_batch": True}, "只认 1、2"),
])
def test_a_condition_that_is_not_understood_is_refused(head, why):
    with pytest.raises(ingest.BatchError, match=why):
        ingest.parse_batch(b"\n".join(json.dumps(x).encode() for x in (head, REC)), 1 << 20)


def test_a_batch_without_a_condition_is_read_as_before():
    parse = lambda head: ingest.parse_batch(b"\n".join(json.dumps(x).encode() for x in (head, REC)), 1 << 20).header
    assert parse({"local_helper_batch": 1, "created_ms": T, "cursors": {"s": {"at": 1}}, "app": "1.2"}) == {
        "created": ingest.ms_to_dt(T), "cursors": {"s": {"at": 1}}, "if_cursors": {}}
    assert parse({"local_helper_batch": 2, "cursors": {"s": None}, "if_cursors": {"s": "new"}}) == {"created": None, "cursors": {"s": None}, "if_cursors": {"s": "new"}}


# ───────────── known erasures ─────────────

def test_a_new_library_does_not_bring_back_what_was_erased(ledger, tmp_path):
    """The rebuilt library holds the same visits again under new ids, as after a cloud sync. Neither does the old one, confirmed or not."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "secret", "kept")
    start(ledger.confirm, c, f)
    ledger.erase(SOURCE)
    library(f, "2026-06-01", "secret", "kept", "later")
    assert counts(collect(c, f)) == (2, 0, 1)
    want = {item("2026-01-01", 2): ["kept"], item("2026-06-01", 2): ["kept"], item("2026-06-01", 3): ["later"]}
    assert ledger.items() == want and at(ledger) == {SOURCE: {"history": 3}}
    library(f, "2026-01-01", "secret", "kept")
    assert counts(start(ledger.confirm, c, f)) == (0, 1, 1) and ledger.items() == want
    clear(c)
    assert counts(start(ledger.confirm, c, f)) == (0, 1, 1) and ledger.items() == want
    assert counts(start(ledger.confirm, ledger.client("device-b"), f)) == (0, 0, 0) and ledger.items() == want

# ───────────── the owner's latest answer ─────────────

@pytest.mark.parametrize("started", [False, True], ids=["new source", "established stream"])
def test_the_owner_chooses_another_writer_before_the_batch_leaves(ledger, tmp_path, started):
    """Two devices ask for one stream. The first is confirmed and runs, then the owner confirms the second one instead."""
    a, b, f = ledger.client("device-a"), ledger.client("device-b"), library(tmp_path / "f", "2026-01-01", "a1")
    if started:
        start(ledger.confirm, ledger.client("device-x"), f)
        sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    claim, rows = "device" if started else "new-source", ledger.items()
    first, second = (pending(ledger, c, f, "确认", claim=claim) for c in (a, b))
    ledger.confirm(*first)
    with pytest.raises(Pending, match="本人"):
        collect(a, f, **before_the_batch(ledger, lambda: ledger.confirm(*second)))
    assert ledger.cursors[SOURCE]["history"][CONFIRMED] == {claim: second[3]} and ledger.items() == rows
    pending(ledger, a, f, "确认", claim=claim)                                     # nor on its next run
    assert counts(collect(b, f)) == (1, 0, 0) and at(ledger) == {SOURCE: {"history": 2 if started else 1}}
    pending(ledger, a, f, "另一台设备", claim="device")


def test_the_active_writer_leaves_a_transfer_to_the_one_it_is_for(ledger, tmp_path):
    a, b, f = ledger.client("device-a"), ledger.client("device-b"), library(tmp_path / "f", "2026-01-01", "a1", marks=("m1",))
    start(ledger.confirm, a, f)
    collect(a, f, stream="bookmarks")
    ask = pending(ledger, b, f, "另一台设备", claim="device")
    sql(f, *(f"INSERT INTO {s} (t, title) VALUES ({T + 9}, 'second')" for s in ("history", "bookmarks")))
    with pytest.raises(Pending, match="本人"):                                      # confirmed while the first one is running
        collect(a, f, **before_the_batch(ledger, lambda: ledger.confirm(*ask)))
    back = pending(ledger, a, f, "本人确认过", claim="device")                       # and when it starts again. Its entry does not say `down`: it is handed over
    assert ledger.cursors[SOURCE]["history"][CONFIRMED] == {"device": ask[3]}
    assert counts(collect(a, f, stream="bookmarks")) == (1, 0, 0)                  # the other stream is not affected

    ledger.confirm(*back)                                                          # the owner changes the answer again: it stays here
    pending(ledger, b, f, "另一台设备", claim="device")
    assert counts(collect(a, f)) == (1, 0, 0) and CONFIRMED not in ledger.cursors[SOURCE]["history"]
    assert counts(start(ledger.confirm, b, f)) == (0, 0, 0) and at(ledger) == {SOURCE: {"history": 2, "bookmarks": 2}}


def test_an_answer_does_not_get_lost_when_the_stream_stops(ledger, tmp_path):
    """`down` is written into the same entry. The owner's unused answer stays in it."""
    c, a, b = ledger.client(), library(tmp_path / "a", "2026-01-01", "a1"), library(tmp_path / "b", "2026-06-01", "b1")
    start(ledger.confirm, c, a)
    collect(c, b)
    ask = pending(ledger, c, a, "以前用过的库又回来了", told=True, claim="library")
    ledger.confirm(*ask)
    sql(a, "UPDATE history SET id = 5")
    pending(ledger, c, a, "看不出", told=True)
    assert ledger.cursors[SOURCE]["history"][CONFIRMED] == {"library": ask[3]}
    sql(a, "UPDATE history SET id = 1")
    assert counts(collect(c, a)) == (0, 1, 0) and CONFIRMED not in ledger.cursors[SOURCE]["history"]


# ───────────── a first position rests on another stream ─────────────

def test_a_new_stream_is_not_admitted_on_a_proof_that_is_gone(ledger, tmp_path):
    """bookmarks may start without a question because history has the same device and account. That has to hold when the batch is stored."""
    a, b, f = ledger.client("device-a"), ledger.client("device-b"), library(tmp_path / "f", "2026-01-01", "a1", marks=("m1",))
    start(ledger.confirm, a, f)
    rows, first = ledger.items(), lambda do: collect(a, f, stream="bookmarks", **before_the_batch(ledger, do))
    with pytest.raises(Pending, match="书签里没有这条流") as e:                       # cleared
        first(lambda: clear(a))
    assert ledger.cursors == {SOURCE: None} and ledger.items() == rows and e.value.ask[:3] == (SOURCE, "bookmarks", "new-stream")

    start(ledger.confirm, a, f)
    ask = pending(ledger, b, f, "另一台设备", claim="device")
    with pytest.raises(Pending, match="书签里没有这条流"):                             # history went to another device
        first(lambda: (ledger.confirm(*ask), collect(b, f)))
    assert set(ledger.cursors[SOURCE]) == {"history"} and ledger.items() == rows
    start(ledger.confirm, a, f)
    ledger.confirm(*pending(ledger, b, f, "另一台设备", claim="device"))
    pending(ledger, a, f, "书签里没有这条流", stream="bookmarks", claim="new-stream")   # or is about to

    # the control: the proof stands, and what the other streams have done meanwhile is merged
    c, g = ledger.client("device-c"), library(tmp_path / "g", "2026-02-02", "c1", marks=("n1",))
    start(ledger.confirm, c, g, OTHER)
    sql(g, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'c2')")
    assert counts(collect(c, g, OTHER, "bookmarks", **before_the_batch(ledger, lambda: collect(c, g, OTHER)))) == (1, 0, 0)
    assert at(ledger)[OTHER] == {"history": 2, "bookmarks": 1}


# ───────────── the state belongs to the collector ─────────────

def test_the_collector_may_change_nested_state_in_place(ledger, tmp_path):
    c, found = ledger.client(), Found("account-1", "2026-01-01", lambda state: state.clear() or True)      # not even this callback reaches the snapshot
    start(ledger.confirm, c, library(tmp_path / "f", "2026-01-01", "a1"))
    open_ = lambda: open_stream(c, SOURCE, "history", found, DAY)
    s = open_()
    s.save([], {"id": 7, "stuck": {"7": "not ready"}, "seen": [[1]]})
    s = open_()
    assert s.state == {"id": 7, "stuck": {"7": "not ready"}, "seen": [[1]]}
    s.state["stuck"].pop("7")
    s.state["seen"][0].append(2)
    s.save([], s.state)
    s.state["stuck"]["8"] = "later"                                                # the same object again, changed after it was saved
    s.save([], s.state)
    entry = ledger.cursors[SOURCE]["history"]
    assert (entry["id"], entry["stuck"], entry["seen"]) == (7, {"8": "later"}, [[1, 2]])

    # another writer is still noticed
    open_().save([], {"id": 9})
    with pytest.raises(Pending, match="别的进程"):
        s.save([], s.state)


# ───────────── a writer that does not know conditions ─────────────

def test_a_protected_stream_is_not_replaced_without_a_condition(ledger, tmp_path):
    """The server offers conditions, but an older client does not use them: its old copy of the bookmark would win."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    old = json.loads(json.dumps(ledger.cursors))
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    collect(c, f)
    before, rec = snapshot(ledger), {"source": "mac:legacy", "kind": "k", "ext_id": "1", "t_event_ms": T, "payload": {"title": "x"}}
    for bookmark in (old[SOURCE], None, {}, [], {"history": {"id": 1}}, {"tasks": {"id": 1}}, {"history": {**before[0][SOURCE]["history"], "conditional": 1}}):
        with pytest.raises(UploadError) as e:                                      # one batch: neither the record nor the other bookmark is stored
            c.upload([rec], cursors={SOURCE: bookmark, "mac:legacy": {"tasks": {"id": 1}}})
        assert (e.value.status, e.value.body) == (409, {"error": "bookmark_protected", "sources": [SOURCE]}) and not e.value.bookmark_changed
        assert snapshot(ledger) == before

    # everything that never asked for this works as before, also next to a protected stream it does not touch
    for n in (5, 3):
        c.upload([rec], cursors={"mac:legacy": {"tasks": {"id": n}}, SOURCE: {**ledger.cursors[SOURCE], "tasks": {"id": n}}})
    assert at(ledger) == {"mac:legacy": {"tasks": 3}, SOURCE: {"history": 2, "tasks": 3}}

    # a reset on purpose: with the condition. Afterwards the stream asks before it starts again
    clear(c)
    assert ledger.cursors[SOURCE] is None
    assert counts(start(ledger.confirm, c, f)) == (0, 2, 0) and at(ledger)[SOURCE] == {"history": 2}


def test_an_unused_answer_is_not_replaced_without_a_condition(ledger, tmp_path):
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    ledger.confirm(*pending(ledger, c, f, "没有收过", claim="new-source"))
    with pytest.raises(UploadError) as e:
        c.upload([], cursors={SOURCE: {"history": {"id": 1}}})
    assert e.value.body["error"] == "bookmark_protected" and counts(collect(c, f)) == (1, 0, 0)


# ───────────── the same number, another item ─────────────

@pytest.mark.parametrize("change, why", [
    (f"UPDATE history SET t = {T + 77}, title = 'another event'", "编号却重新用过"),
    ("DELETE FROM history", "看不出"),
    (None, None),
], ids=["reused", "cannot tell", "unchanged"])
def test_a_library_that_returns_is_checked_at_the_position_it_was_left_at(ledger, tmp_path, change, why):
    c, a, b = ledger.client(), library(tmp_path / "a", "2026-01-01", "first"), library(tmp_path / "b", "2026-06-01", "b1", marks=("m1",))
    start(ledger.confirm, c, a)
    collect(c, b)
    want = {item("2026-01-01", 1): ["first"], item("2026-06-01", 1): ["b1"]}
    assert ledger.items() == want
    if change is None:
        assert counts(start(ledger.confirm, c, a)) == (0, 1, 0) and ledger.items() == want and at(ledger) == {SOURCE: {"history": 1}}
        assert len(ledger.cursors[SOURCE]["history"]["past"]) == 1                 # now the other one is the earlier one
        return
    sql(a, change, f"INSERT INTO history (t, title) VALUES ({T + 99}, 'after')")
    pending(ledger, c, a, why, told=True)                                          # not a question: no answer replaces the proof
    pending(ledger, c, a, why, told=True)
    assert ledger.items() == want and counts(collect(c, b, stream="bookmarks")) == (1, 0, 0)
    assert counts(collect(c, b)) == (0, 0, 0) and "down" not in ledger.cursors[SOURCE]["history"]      # the current library goes on


A, B = "2026-01-01", "2026-06-01"


def left(cursor: dict, born: str = A) -> list[int]:
    """The positions of this library that its replay has not reached yet, or where it was left if another one is in use."""
    at = cursor["history"]["past"].get(hashlib.sha256(born.encode()).hexdigest()[:16], [])
    return sorted(p["id"] for p in (at if isinstance(at, list) else [at]))


def returned(ledger: Ledger, c: Client, tmp_path: Path, **first) -> tuple[Path, Path, dict]:
    """A was read through row 3, then B. A is back, the owner confirmed it, and the first run of its replay is stored. `first`: how that run reads.
    Returns both libraries and the items, which the replay must not change."""
    a, b = library(tmp_path / "a", A, "a1", "a2", "a3", marks=("m1",)), library(tmp_path / "b", B, "b1")
    start(ledger.confirm, c, a, every=first.get("every", False))
    assert counts(collect(c, b)) == (1, 0, 0) and left(ledger.cursors[SOURCE]) == [3]
    rows = ledger.items()
    assert counts(start(ledger.confirm, c, a, **first)) == (0, first.get("page", 3), 0) and ledger.items() == rows
    return a, b, rows


REUSED = ("DELETE FROM history WHERE id = {0}", "INSERT INTO history VALUES ({0}, %d, 'another event')" % (T + 10**9))


def reuse(path: Path, native: int) -> None:
    sql(path, *(s.format(native) for s in REUSED))


@pytest.mark.parametrize("page", [1, 2])
@pytest.mark.parametrize("every, change, why", [
    (False, 3, "编号却重新用过"),                                                   # the row the library was left at
    (True, 3, "编号却重新用过"),
    (True, 2, "编号却重新用过"),                                                    # only a collector that proves every row can see this one
    (False, None, "看不出"),                                                       # the row is gone
], ids=["the last row", "every row", "a row before the last", "cannot tell"])
def test_an_interrupted_replay_is_still_checked_at_the_old_position(ledger, tmp_path, page, every, change, why):
    """The first page says nothing about the rows after it. Before, it replaced the only position that did."""
    c = ledger.client()
    a, _, rows = returned(ledger, c, tmp_path, page=page, every=every)
    assert at(ledger)[SOURCE]["history"] == page and left(ledger.cursors[SOURCE]) == [3]
    good = a.read_bytes()
    sql(a, "DELETE FROM history WHERE id = 3") if change is None else reuse(a, change)
    sql(a, f"INSERT INTO history (id, t, title) VALUES (9, {T}, 'after')")
    for _ in range(2):
        pending(ledger, c, a, why, told=True, every=every)                         # not a question: no answer replaces the proof
    assert ledger.items() == rows and left(ledger.cursors[SOURCE]) == [3]
    assert counts(collect(c, a, stream="bookmarks")) == (1, 0, 0)                  # the other stream goes on

    a.write_bytes(good)                                                            # the right copy is back: it goes on where it stood, and nothing is new
    rows = ledger.items()
    assert counts(collect(c, a, every=every)) == (0, 3 - page, 0) and ledger.items() == rows
    assert at(ledger)[SOURCE]["history"] == 3 and left(ledger.cursors[SOURCE]) == [] and left(ledger.cursors[SOURCE], B) == [1] and "down" not in ledger.cursors[SOURCE]["history"]


def test_a_replay_that_stored_nothing_yet_is_checked_as_well(ledger, tmp_path):
    c = ledger.client()
    a, b, rows = returned(ledger, c, tmp_path, page=0)
    assert "id" not in ledger.cursors[SOURCE]["history"] and left(ledger.cursors[SOURCE]) == [3]
    reuse(a, 3)
    with pytest.raises(Pending, match="编号却重新用过"):
        collect(c, a)
    assert ledger.items() == rows
    assert counts(start(ledger.confirm, c, b)) == (0, 1, 0) and left(ledger.cursors[SOURCE]) == [3]       # an empty position adds nothing to what A was left at


@pytest.mark.parametrize("changed", [1, 3, None], ids=["the replay's position", "the first position", "unchanged"])
def test_a_library_that_is_left_again_before_its_replay_caught_up(ledger, tmp_path, changed):
    """Which position lies further cannot be seen from here, so both stay."""
    c = ledger.client()
    a, b, rows = returned(ledger, c, tmp_path, page=1)
    for _ in range(3):                                                             # the same interruption again and again does not add up
        assert counts(start(ledger.confirm, c, b)) == (0, 1, 0) and left(ledger.cursors[SOURCE]) == [1, 3]
        assert counts(start(ledger.confirm, c, a, page=1)) == (0, 1, 0) and left(ledger.cursors[SOURCE]) == [3]
    start(ledger.confirm, c, b)
    if changed:
        reuse(a, changed)
        pending(ledger, c, a, "编号却重新用过", told=True)
        assert ledger.items() == rows and counts(collect(c, b)) == (0, 0, 0)
        return
    ledger.confirm(*pending(ledger, c, a, "以前用过的库又回来了", told=True, claim="library"))
    assert [counts(collect(c, a, land=True)) for _ in range(3)] == [(0, 1, 0), (0, 2, 0), (0, 0, 0)]
    assert left(ledger.cursors[SOURCE]) == [] and ledger.items() == rows
    start(ledger.confirm, c, b)
    assert left(ledger.cursors[SOURCE]) == [3]                                                     # one complete replay: one position


@pytest.mark.parametrize("changed", [3, 5])
def test_a_replay_that_ran_past_the_old_position_keeps_both(ledger, tmp_path, changed):
    """A was used in the meantime, and this collector does not end a page at row 3. Nothing proves that 5 covers 3, so 3 is checked as before."""
    c, a, b = ledger.client(), library(tmp_path / "a", A, "a1", "a2", "a3"), library(tmp_path / "b", B, "b1")
    start(ledger.confirm, c, a)
    collect(c, b)
    sql(a, *(f"INSERT INTO history (t, title) VALUES ({T + n * 60_000}, 'a{n}')" for n in (4, 5)))
    assert counts(start(ledger.confirm, c, a)) == (2, 3, 0) and at(ledger) == {SOURCE: {"history": 5}} and left(ledger.cursors[SOURCE]) == [3]
    good, rows = a.read_bytes(), ledger.items()
    reuse(a, changed)
    pending(ledger, c, a, "编号却重新用过", told=True)
    a.write_bytes(good)
    assert counts(collect(c, a)) == (0, 0, 0)
    start(ledger.confirm, c, b)
    assert left(ledger.cursors[SOURCE]) == [3, 5]
    reuse(a, changed)
    pending(ledger, c, a, "编号却重新用过", told=True)
    assert ledger.items() == rows


def test_a_page_that_ends_at_the_old_position_proves_that_the_replay_is_there(ledger, tmp_path):
    """From then on the stream's own position is the check. The browser may drop old visits again, as before the change of libraries."""
    c, a, b = ledger.client(), library(tmp_path / "a", A, "a1", "a2", "a3"), library(tmp_path / "b", B, "b1")
    start(ledger.confirm, c, a)
    collect(c, b)
    sql(a, *(f"INSERT INTO history (t, title) VALUES ({T + n * 60_000}, 'a{n}')" for n in (4, 5)))
    assert counts(start(ledger.confirm, c, a, land=True)) == (0, 3, 0) and at(ledger) == {SOURCE: {"history": 3}} and left(ledger.cursors[SOURCE]) == []
    assert counts(collect(c, a, land=True)) == (2, 0, 0) and at(ledger) == {SOURCE: {"history": 5}}
    sql(a, "DELETE FROM history WHERE id <= 3", f"INSERT INTO history (t, title) VALUES ({T + 360_000}, 'a6')")
    assert counts(collect(c, a)) == (1, 0, 0) and ledger.items() == {**{item(A, n): [f"a{n}"] for n in range(1, 7)}, item(B, 1): ["b1"]}


def test_an_edited_row_in_a_replay_is_a_version(ledger, tmp_path):
    """The number still means the same visit, so the check does not stop it: only its title was corrected."""
    c = ledger.client()
    a, _, rows = returned(ledger, c, tmp_path, page=1)
    sql(a, "UPDATE history SET title = 'a2, corrected' WHERE id = 2")
    assert counts(collect(c, a)) == (1, 1, 0) and ledger.items() == {**rows, item(A, 2): ["a2", "a2, corrected"]} and left(ledger.cursors[SOURCE]) == []


def test_two_writers_during_a_replay(ledger, tmp_path):
    """The one that lost neither moves the position nor decides what is still to be checked."""
    c, other = ledger.client(), ledger.client("device-b")
    a, b, rows = returned(ledger, c, tmp_path, page=1)
    with pytest.raises(Pending, match="别的进程"):                                  # it would have caught up, the other one stored less
        collect(c, a, **before_the_batch(ledger, lambda: collect(c, a, page=1)))
    assert at(ledger)[SOURCE]["history"] == 2 and left(ledger.cursors[SOURCE]) == [3]
    ask = pending(ledger, other, a, "另一台设备", claim="device")
    good = a.read_bytes()
    reuse(a, 3)
    ledger.confirm(*ask)
    pending(ledger, other, a, "编号却重新用过")                                     # handed over: the other device gets the check as well
    a.write_bytes(good)
    assert counts(collect(other, a)) == (0, 1, 0) and left(ledger.cursors[SOURCE]) == [] and ledger.items() == rows
    with pytest.raises(Pending, match="别的进程"):                                  # one that was opened in A before the library changed
        collect(other, a, meanwhile=lambda: start(ledger.confirm, other, b))
    assert at(ledger)[SOURCE]["history"] == 1 and left(ledger.cursors[SOURCE]) == [3] and ledger.items() == rows


def test_a_position_is_given_up_only_when_the_batch_is_stored(ledger, tmp_path):
    c = ledger.client()
    returned(ledger, c, tmp_path, page=1)
    s = open_stream(c, SOURCE, "history", Found("account-1", A, lambda _: True), DAY)
    old = s.unreached
    assert old == [{"id": 3, "t": T + 120_000}]
    s.unreached.clear()                                                            # a copy
    ledger.fails = True
    with pytest.raises(UploadError):
        s.save([], {**s.state, **old[0]})
    ledger.fails = False
    s.save([], {**s.state, "id": 2, "t": T + 60_000})
    assert s.unreached == old and left(ledger.cursors[SOURCE]) == [3]
    s.save([], {**s.state, **old[0], "stuck": {"2": "why"}})                       # what is stuck there is not part of the position
    assert s.unreached == [] and left(ledger.cursors[SOURCE]) == []


@pytest.mark.parametrize("old, near, same", [
    ({"id": 1}, {"id": True}, {"id": 1}), ({"page": "c", "n": [1]}, {"page": "c", "n": [1.0]}, {"n": [1], "page": "c"}),
    ({"at": 1e16}, {"at": 1e15}, {"at": 1e16}), ({"id": 1, "x": None}, {"id": 1}, {"id": 1, "x": None}), ({"page": "z9"}, {"page": "a1"}, {"page": "z9"}),
], ids=["true", "nested", "exponent", "null", "no order"])
def test_only_the_same_position_is_the_old_position(ledger, tmp_path, old, near, same):
    """The position belongs to the collector. Nothing here knows which one is further, so nothing is compared but equality, as JSON."""
    c, asked = ledger.client(), []
    start(ledger.confirm, c, library(tmp_path / "f", "2025-01-01", "f1"))
    opened = lambda born: open_stream(c, SOURCE, "history", Found("account-1", born, lambda p: asked.append(p) or True), DAY)
    opened(A).save([], old)
    opened(B).save([], {"id": 7})
    with pytest.raises(Pending) as e:
        opened(A)
    ledger.confirm(*e.value.ask)
    opened(A).save([], near)
    asked.clear()
    s = opened(A)
    assert [json.dumps(p) for p in asked] == [json.dumps(p) for p in (near, streams._stored(old))] and len(s.unreached) == 1
    s.save([], same)
    asked.clear()
    assert opened(A).unreached == [] and len(asked) == 1


def test_an_empty_library_that_returns_has_nothing_to_catch_up_with(ledger, tmp_path):
    c, a, b = ledger.client(), library(tmp_path / "a", A), library(tmp_path / "b", B, "b1")
    start(ledger.confirm, c, a)
    collect(c, b)
    sql(a, f"INSERT INTO history (t, title) VALUES ({T}, 'a1')")
    assert counts(start(ledger.confirm, c, a)) == (1, 0, 0) and list(ledger.cursors[SOURCE]["history"]["past"].values()) == [{"id": 1, "t": T}]


def test_two_streams_with_one_kind_and_the_same_numbers(ledger, tmp_path):
    """The number alone would make them one item with two versions."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1")
    start(ledger.confirm, c, f)
    found = Found("account-1", "2026-01-01", lambda _: True)
    one, two = (open_stream(c, SOURCE, name, found, DAY) for name in ("inbox", "outbox"))
    rec = lambda s, title: {"source": SOURCE, "kind": "message", "ext_id": s.ext_id(1), "t_event_ms": T, "t_captured_ms": T, "payload": {"title": title}}
    assert counts(one.save([rec(one, "in")], {"id": 1})) == counts(two.save([rec(two, "out")], {"id": 1})) == (1, 0, 0)
    assert {k: v for k, v in ledger.items().items() if k[0] == "message"} == {("message", one.ext_id(1)): ["in"], ("message", two.ext_id(1)): ["out"]}
    with pytest.raises(ValueError, match="ext_id"):                                # an item of the other stream
        two.save([rec(one, "in")], {"id": 2})
    for nothing in (None, ""):
        with pytest.raises(ValueError, match="编号"):
            one.ext_id(nothing)


# ───────────── what JSON would turn into something else ─────────────

class Text(str):
    def __str__(self) -> str:
        return "another text"


NOT_TEXT = (False, True, 1.0, decimal.Decimal(1), b"1", ["1"], ("1",), {"id": 1}, "\0", "1\0", "\ud800", "\ud83d\ude00", Text("1"))     # nor an integer
LOSSY = ({"ids": {"1": 9, 1: 2}}, {1: 1}, {"x": [{"y": ({None: 1},)}]}, {"x": {True: 1}}, {"x": {1.0: 1}}, {"stuck": {42: "why"}},
         {"x": {"\ud83d\ude00": 9, "\U0001f600": 2}}, {"x": {Text("1"): 1}})
CONTEXTS = {**{f"precision {n}": decimal.Context(prec=n) for n in (1, 6, 60)},
            "every trap": decimal.Context(prec=6, Emin=0, Emax=0, traps=list(decimal.getcontext().traps))}


def opened(confirm, client: Client, name: str = "history", born: str = A, source: str = SOURCE) -> streams.Stream:
    """The stream of a library that can prove every position. The owner confirms what it asks."""
    again = lambda: open_stream(client, source, name, Found("account-1", born, lambda _: True), DAY)
    try:
        return again()
    except Pending as e:
        confirm(*e.ask)
        return again()


def test_only_text_or_an_integer_is_an_id(ledger):
    """False became "False": two versions of one item, and the position moved past both. NUL is removed before sending, and nothing would be left."""
    c = ledger.client()
    s = opened(ledger.confirm, c)
    rec = lambda native: {"source": SOURCE, "kind": "browser.history", "ext_id": s.ext_id(native), "t_event_ms": T, "t_captured_ms": T, "payload": {"title": "x"}}
    for wrong in (*NOT_TEXT, None, ""):
        with pytest.raises(ValueError, match="编号"):
            s.save([rec("False"), rec(wrong)], {"id": 2})
    with pytest.raises(ValueError, match="ext_id"):
        s.save([{**rec("1"), "ext_id": s.ext_id("1")[:-1]}], {"id": 1})
    assert ledger.puts == 0 and ledger.items() == {}

    good = ("False", 12, 0, -3, 10**30, "0012", " 12 ", " ", "1.0", "\U0001f600")
    assert counts(s.save([rec(n) for n in good], {"id": 2})) == (len(good), 0, 0)
    assert ledger.items() == {item(A, n): ["x"] for n in good}                     # as it is, nothing trimmed
    assert counts(s.save([rec("12"), rec("0")], {"id": 2})) == (0, 2, 0)           # the same items as 12 and 0


def test_only_text_names_a_source_a_stream_an_account_or_a_library(ledger, monkeypatch):
    """Stream 1 found no position, started again, and was stored over the one of "1"."""
    c = ledger.client()
    opened(ledger.confirm, c, "1").save([], {"id": 9})
    late, good = opened(ledger.confirm, c, "2"), (SOURCE, "1", "account-1", A)
    before = json.dumps(ledger.cursors)
    with monkeypatch.context() as m:
        m.setattr(c, "exchange", lambda _: pytest.fail("the server was asked"))
        for i, what in enumerate(("来源", "流", "账户", "库")):
            for wrong in (1, 0, *NOT_TEXT, *((None, "") if i < 2 else ())):
                source, name, account, born = *good[:i], wrong, *good[i + 1:]
                with pytest.raises(ValueError, match=f"^{what}"):
                    open_stream(c, source, name, Found(account, born, lambda _: True), DAY)
                if i < 2:
                    with pytest.raises(ValueError, match=f"^{what}"):
                        before_reading(c, source, name)
        for field, wrong in (("name", 1), ("source", [SOURCE])):                   # changed after it was opened
            with monkeypatch.context() as own, pytest.raises(ValueError, match="文字"):
                own.setattr(late, field, wrong)
                late.save([], {"id": 2})
    assert json.dumps(ledger.cursors) == before and opened(ledger.confirm, c, "1").state == {"id": 9}
    for account, born in ((None, A), ("", A), ("account-1", None), ("account-1", "")):                 # not known is still a reason to wait
        with pytest.raises(Pending, match="说不出"):
            open_stream(c, SOURCE, "1", Found(account, born, lambda _: True), DAY)
    assert counts(late.save([], {"id": 2})) == (0, 0, 0) and at(ledger) == {SOURCE: {"1": 9, "2": 2}}


@pytest.mark.parametrize("context", CONTEXTS.values(), ids=CONTEXTS)
def test_the_callers_decimal_context_changes_no_position(ledger, context):
    """With six digits 123456789.25 was stored as 123457000, where the library was left, and the row there was not checked any more."""
    c = ledger.client()
    for born, n in ((A, 123457000), (B, 1)):
        opened(ledger.confirm, c, born=born).save([], {"id": n})
    s, x = opened(ledger.confirm, c), [1e16, -1.5e+300, -0.0, 5e-324, 123456789.25]
    with decimal.localcontext(context):
        for n in (123456789.25, 123457000.0):                                      # the second one is written differently: no proof either
            s.save([], {"id": n, "x": x})
            entry = ledger.cursors[SOURCE]["history"]
            assert json.dumps([entry["id"], entry["x"]]) == f"[{n}, [10000000000000000, -15{'0' * 299}, 0.0, 5e-324, 123456789.25]]"
            assert s.unreached == [{"id": 123457000}] and left(ledger.cursors[SOURCE]) == [123457000]
        ledger.fails = True
        with pytest.raises(UploadError):
            s.save([], {"id": 123457000})
        assert s.unreached == [{"id": 123457000}] and left(ledger.cursors[SOURCE]) == [123457000]
        ledger.fails = False
        s.save([], {"id": 123457000})
    assert s.unreached == left(ledger.cursors[SOURCE]) == [] and at(ledger) == {SOURCE: {"history": 123457000}}


def test_a_key_that_is_not_text_is_not_saved(ledger):
    """{"1": 9, 1: 2} is one key in JSON, and the 9 was gone."""
    c = ledger.client()
    s = opened(ledger.confirm, c)
    s.save([], {"id": 1})
    before, puts = json.dumps(ledger.cursors), ledger.puts
    for lossy in LOSSY:
        with pytest.raises(ValueError, match="每一层的键"):
            s.save([], {"id": 2, **lossy})
    assert (json.dumps(ledger.cursors), ledger.puts) == (before, puts)
    opened(ledger.confirm, c, "bookmarks").save([], {"id": 5})
    good = {"id": 2, "ids": {"1": 9, "2": [{"": 1}]}, "stuck": {"42": "why"}}
    s.save([], good)
    assert opened(ledger.confirm, c).state == good and at(ledger) == {SOURCE: {"history": 2, "bookmarks": 5}}


# ───────────── a new source id next to one that is closed ─────────────

NOW, PAST = datetime.now(timezone.utc), datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("general", [None, (REVOKE, None), (ALLOW, PAST)], ids=["nothing general", "general withdrawn", "general expired"])
@pytest.mark.parametrize("effect", [(DENY, None), (REVOKE, None), (ALLOW, PAST)], ids=["denied", "withdrawn", "expired"])
@pytest.mark.parametrize("party", ["device-a", ANY])
def test_a_new_id_does_not_reopen_a_closed_source(ledger, tmp_path, effect, party, general):
    """Collecting is allowed for every source. The old one is closed to the device; about the new one nothing was said, so it would be open.
    party *: no decision names the device. general: what is left of a decision for every source and every device. It closes nothing by itself."""
    c, f, third = ledger.client(), library(tmp_path / "f", "2026-01-01", "a1"), "mac-a:browser:account-3"
    start(ledger.confirm, c, f)
    start(ledger.confirm, c, f, third, account="account-3")
    ledger.decisions |= {(SOURCE, ACCESS, party): effect} | ({(ANY, ACCESS, ANY): general} if general else {})
    decided, kept = dict(ledger.decisions), json.dumps(ledger.cursors[SOURCE])
    with pytest.raises(UploadError, match="not_authorized"):
        collect(c, f)
    ask = pending(ledger, c, f, "没有收过", source=OTHER, claim="new-source")
    for outside in ((), (third,)):                                                 # not acknowledged, or another one was
        with pytest.raises(ValueError, match=SOURCE):
            ledger.confirm(*ask, outside=outside)
    assert pending(ledger, c, f, "没有收过", source=OTHER, claim="new-source") == ask and OTHER not in ledger.cursors
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    assert counts(collect(c, f, third, account="account-3")) == (1, 0, 0)          # a source that has nothing to do with it goes on

    ledger.confirm(*ask, outside=(SOURCE,))
    assert counts(collect(c, f, OTHER)) == (2, 0, 0) and counts(collect(c, f, OTHER)) == (0, 0, 0)
    with pytest.raises(UploadError, match="not_authorized"):                       # the acknowledgement opens nothing: the old one is as closed as before
        collect(c, f)
    assert (ledger.decisions, json.dumps(ledger.cursors[SOURCE])) == (decided, kept)


def test_which_closed_sources_are_named():
    """What `Rules.closed` says decides, for every device a decision names and for one that none names.
    A decision for every source and every device that was withdrawn or ran out closes nothing, so with it every answer stays the same."""
    old, new, a, every = "s:old", "s:new", "device-a", (ANY, ACCESS, ANY)
    base = {(ANY, x, HERE): (ALLOW, None) for x in (COLLECT, RETAIN)}
    no = (DENY, None), (REVOKE, None), (ALLOW, NOW)
    for general in ({}, {every: (REVOKE, None)}, {every: (ALLOW, NOW)}):
        named = lambda more: ingest.unbound(new, [], Rules(NOW, base | general | more, {}))
        for effect in no:
            for party in (a, ANY):
                assert named({(old, ACCESS, party): effect}) == [old]
                assert named({(old, ACCESS, party): effect, (new, ACCESS, party): (DENY, None)}) == []       # the new one is closed as well
                assert named({(old, ACCESS, party): effect, every: (DENY, None)}) == []                     # so is every source
            assert named({(ANY, ACCESS, a): effect}) == []                                                  # for every source: it holds for the new one too
            for source in (new, ANY):
                assert named({(old, ACCESS, ANY): effect, (source, ACCESS, a): (DENY, None)}) == [old]       # the new one is closed to one device only
        assert named({(old, ACCESS, ANY): (REVOKE, None), (old, ACCESS, a): (ALLOW, None)}) == [old]         # still closed to all the others
        assert named({(old, ACCESS, a): (ALLOW, None)}) == named({}) == []
        assert named({(old, ACCESS, a): (DENY, None), ("s:third", ACCESS, a): (ALLOW, None), ("s:fourth", RETAIN, HERE): (REVOKE, None)}) == ["s:fourth", old]


# ───────────── the mail collector ─────────────

class Mailbox:
    """What run_imap uses of imaplib, for one folder. login: the name does not matter, it is the same mailbox."""
    mails: dict[int, bytes] = {}
    validity, logins = 7, 0

    def __init__(self, *_a, **_kw) -> None: ...

    def login(self, user, password):
        Mailbox.logins += 1

    def select(self, mailbox, readonly):
        return "OK", [b"1"]

    def response(self, code):
        return code, [str(self.validity).encode()]

    def noop(self): ...

    def logout(self): ...

    def uid(self, command, *args):
        if command == "search":
            first, _, on = args[1].removeprefix("UID ").partition(":")
            return "OK", [" ".join(str(u) for u in sorted(self.mails) if u == int(first) or on and u > int(first)).encode()]
        return "OK", [x for u in map(int, args[0].split(",")) for x in ((b"%d (UID %d BODY[] {%d}" % (u, u, len(self.mails[u])), self.mails[u]), b")")]


class Slept(Exception): ...


@pytest.fixture()
def mail(ledger, monkeypatch, tmp_path):
    """`python -m collectors.imap_mail`, one round, with this IMAP_USER and MAIL_SOURCE. Returns the subjects of a source."""
    def mails(*subjects: str) -> dict[int, bytes]:
        when = lambda i: format_datetime(datetime.fromtimestamp((T + i * 60_000) / 1000, timezone.utc))
        return {i + 1: f"Subject: {s}\r\nDate: {when(i)}\r\n\r\n{s}\r\n".encode() for i, s in enumerate(subjects)}

    def slept(_seconds):
        raise Slept
    monkeypatch.setattr(Mailbox, "mails", mails("secret", "kept"))
    monkeypatch.setattr(Mailbox, "logins", 0)
    monkeypatch.setattr(imap_mail.imaplib, "IMAP4_SSL", Mailbox)
    monkeypatch.setattr(imap_mail.time, "sleep", slept)
    monkeypatch.setattr(imap_mail, "Client", lambda _url, _token: ledger.client())
    for k in ("LOCAL_HELPER_URL", "LOCAL_HELPER_TOKEN", "IMAP_HOST", "IMAP_PASSWORD"):
        monkeypatch.setenv(k, "invented")
    for i, raw in Mailbox.mails.items():
        (tmp_path / f"{i}.eml").write_bytes(raw)

    def run(user: str | None, source: str | None = None, how: str = "imap") -> None:
        for k, v in (("IMAP_USER", user), ("MAIL_SOURCE", source)):
            monkeypatch.setenv(k, v) if v else monkeypatch.delenv(k, raising=False)
        if how == "dir":
            imap_mail.main(["dir", str(tmp_path)])
        else:
            with pytest.raises(Slept):
                imap_mail.main(["imap"])
    return run


def subjects(ledger: Ledger) -> dict[str, list[str]]:
    out: dict = {}
    for (source, *_), versions in ledger.rows.items():
        out.setdefault(source, []).extend(p["subject"] for _, p in versions)
    return {s: sorted(x) for s, x in out.items()}


ADA, RENAMED = "ada@example.test", "ada.new@example.test"


def refused_without_an_id(ledger: Ledger, mail, monkeypatch, user: str | None, how: str) -> str:
    """The run ends before anything happens: no login, no question to the server, nothing stored. Returns what it says."""
    before = lambda: (json.dumps(ledger.cursors), subjects(ledger), ledger.puts, ledger.sent, Mailbox.logins)
    was = before()
    with monkeypatch.context() as m, pytest.raises(SystemExit) as e:
        m.setattr(imap_mail, "Client", lambda *_: pytest.fail("the server was asked"))
        m.setattr(Mailbox, "uid", lambda *_: pytest.fail("the mailbox was listed"))
        mail(user, how=how)
    assert before() == was and "没有写 MAIL_SOURCE" in str(e.value)
    return str(e.value)


@pytest.mark.parametrize("how", ["imap", "dir"])
@pytest.mark.parametrize("known", ["never received", "empty bookmark", "other mail"])
def test_a_renamed_mail_account_keeps_its_source(ledger, mail, monkeypatch, how, known):
    """Only the login name changes. Whatever the server has under the new name, it does not say that this mailbox always had it:
    before, the mail was read again as another source, and what was erased came back."""
    old, new, c = f"mail:{ADA}", f"mail:{RENAMED}", ledger.client()
    mail(ADA, old)
    assert subjects(ledger) == {old: ["kept", "secret"]}
    ledger.erase(old)
    want = {old: ["kept"]}
    if known == "empty bookmark":
        c.upload([], cursors={new: {"mailboxes": {}}})
    if known == "other mail":
        with monkeypatch.context() as m:
            m.setattr(Mailbox, "mails", {1: b"Subject: other\r\nDate: Mon, 07 Dec 2026 10:00:00 +0000\r\n\r\nother\r\n"})
            mail(RENAMED, new)
        want[new] = ["other"]
    assert subjects(ledger) == want and (new in ledger.received) == (known != "never received")
    monkeypatch.setattr(Mailbox, "validity", 8)                                    # the mailbox numbers its mail anew, so all of it would be read

    said = refused_without_an_id(ledger, mail, monkeypatch, RENAMED, how)
    assert "mail:<原来的 IMAP_USER>" in said and subjects(ledger) == want

    # another mailbox with an id of its own is not affected
    mail("bob@example.test", "mail:bob", how)
    assert subjects(ledger) == (want := {**want, "mail:bob": ["kept", "secret"]})

    # with the id it had: goes on there, new mail arrives, and what was erased stays away
    later = {3: b"Subject: later\r\nDate: Tue, 08 Dec 2026 10:00:00 +0000\r\n\r\nlater\r\n"}
    monkeypatch.setattr(Mailbox, "mails", {**Mailbox.mails, **later})
    if how == "dir":                                                               # the folder has the first two only
        mail(RENAMED, old, how)
        assert subjects(ledger) == want
    mail(RENAMED, old)
    assert subjects(ledger) == {**want, old: ["kept", "later"]}
    assert ledger.cursors[old]["mailboxes"] == {"INBOX": {"uidvalidity": 8, "last_uid": 3}}


@pytest.mark.parametrize("how", ["imap", "dir"])
def test_a_mail_installation_that_never_set_its_id_names_it_once(ledger, mail, monkeypatch, how):
    """From here it looks like a renamed one. Under the id it had, it goes on from its position and stores nothing twice."""
    mail(ADA, f"mail:{ADA}")
    before = json.dumps(ledger.cursors), subjects(ledger)
    assert f"MAIL_SOURCE=mail:{ADA}\n" in refused_without_an_id(ledger, mail, monkeypatch, ADA, how)
    for blank in ("", "  "):
        monkeypatch.setenv("MAIL_SOURCE", blank)
        with pytest.raises(SystemExit, match="没有写 MAIL_SOURCE"):
            imap_mail.main(["imap"])
    mail(ADA, f"mail:{ADA}", how)
    assert (json.dumps(ledger.cursors), subjects(ledger)) == before
    ledger.decisions[(f"mail:{ADA}", RETAIN, HERE)] = (DENY, None)                 # naming it does not replace the permission
    with pytest.raises(UploadError, match="not_authorized"):
        mail(ADA, f"mail:{ADA}")


@pytest.mark.parametrize("known", [False, True], ids=["never imported", "imported before"])
def test_the_import_id_is_named_as_well(ledger, mail, monkeypatch, known):
    """`mail:import` is fixed, but a run arrived at it just by losing its IMAP_USER, and brought back what was erased under the other id."""
    mail(ADA, f"mail:{ADA}")
    if known:
        mail(None, "mail:import", "dir")
    for source in ledger.received.copy():
        ledger.erase(source)
    want = {f"mail:{ADA}": ["kept"], **({"mail:import": ["kept"]} if known else {})}
    assert "MAIL_SOURCE=mail:import\n" in refused_without_an_id(ledger, mail, monkeypatch, None, "dir")
    assert subjects(ledger) == want
    mail(None, f"mail:{ADA}", "dir")
    if known:
        mail(None, "mail:import", "dir")                                           # an import that always used it keeps it, with its own erasures
    assert subjects(ledger) == want


def test_limit_a_mail_source_changed_on_purpose(ledger, mail, monkeypatch):
    """What MAIL_SOURCE says is taken as it is. The collector cannot see which mailbox had which id."""
    mail(ADA, "mail:one")
    ledger.erase("mail:one")
    mail(ADA, "mail:two")                                                          # the same mail under another id: the erasure does not reach it
    assert subjects(ledger) == {"mail:one": ["kept"], "mail:two": ["kept", "secret"]}
    monkeypatch.setattr(Mailbox, "mails", {i: b"Subject: bob %d\r\nDate: Mon, 07 Dec 2026 10:00:00 +0000\r\n\r\nx\r\n" % i for i in (1, 2, 3)})
    mail("bob@example.test", "mail:one")                                           # another mailbox under a used id: read from the other one's position
    assert subjects(ledger)["mail:one"] == ["bob 3", "kept"]


# ───────────── collectors from before the protection, on a source that has a protected stream ─────────────

SHARED = "mail:synthetic"
LATER = b"Subject: later\r\nDate: Tue, 08 Dec 2026 10:00:00 +0000\r\n\r\nlater\r\n"


def stored(ledger: Ledger) -> dict:
    """Everything a refused batch must leave as it was."""
    return {"bookmarks": json.dumps(ledger.cursors), "records": sorted((*k, len(v)) for k, v in ledger.rows.items()),
            "batches": len(ledger.receipts), "files": set(ledger.files)}


def arriving(ledger: Ledger, monkeypatch) -> list[tuple[dict | None, int]]:
    """Every batch that arrives from now on, also a refused one: its bookmarks and how many records it has."""
    seen, accept = [], ledger.accept

    def look(raw: bytes, device: str) -> httpx.Response:
        head, *rest = ingest._decompress(raw, None)[0].strip().split(b"\n")
        seen.append((json.loads(head).get("cursors"), len(rest)))
        return accept(raw, device)
    monkeypatch.setattr(ledger, "accept", look)
    return seen


def box(last: int, name: str = "INBOX", **more) -> dict:
    return {"mailboxes": {name: {"uidvalidity": 7, "last_uid": last, **more}}}


def test_the_mail_collector_stops_at_a_protected_bookmark(ledger, mail, monkeypatch):
    """It knows only its own entry, so its bookmark drops the other one. The mail was sent again without a bookmark, and stored."""
    c = ledger.client()
    mail(ADA, SHARED)
    opened(ledger.confirm, c, "inbound", source=SHARED).save([], {"id": 1})
    monkeypatch.setattr(Mailbox, "mails", {**Mailbox.mails, 3: LATER})
    before, sent = stored(ledger), arriving(ledger, monkeypatch)
    for _ in range(2):                                                             # started again: the same
        with pytest.raises(UploadError) as e:
            mail(ADA, SHARED)
        assert (e.value.status, e.value.body) == (409, {"error": "bookmark_protected", "sources": [SHARED]})
        assert sent == [({SHARED: box(3)}, 1)] and stored(ledger) == before        # one batch: no second one without the bookmark, none with `down`
        sent.clear()

    mail("bob@example.test", "mail:bob")                                           # the same mailbox under a source without a protected stream
    assert subjects(ledger) == {SHARED: ["kept", "secret"], "mail:bob": ["kept", "later", "secret"]} and ledger.cursors["mail:bob"] == box(3)

    # the protection ends on purpose: the mail goes on where it stood, and nothing was skipped
    c.upload([], cursors={SHARED: box(2)}, if_cursors={SHARED: bookmark_version(c.exchange([SHARED]), SHARED)})
    mail(ADA, SHARED)
    assert subjects(ledger)[SHARED] == ["kept", "later", "secret"] and ledger.cursors[SHARED] == box(3)


def test_the_mail_collector_stops_at_a_refused_header(ledger, mail, monkeypatch):
    """A folder with the name of the owner's answer. The header is refused, whatever mail is in it."""
    folders = {'"INBOX"': Mailbox.mails, f'"{CONFIRMED}"': {1: LATER}, '"Confirmed"': {1: LATER}}

    def select(self, mailbox, readonly):
        self.mails = folders[mailbox]
        return "OK", [b"1"]
    monkeypatch.setattr(Mailbox, "select", select)
    mail(ADA, SHARED)
    before, sent = stored(ledger), arriving(ledger, monkeypatch)
    monkeypatch.setenv("IMAP_MAILBOXES", f"INBOX,{CONFIRMED}")
    with pytest.raises(UploadError) as e:
        mail(ADA, SHARED)
    assert (e.value.status, e.value.body["error"], [b["line"] for b in e.value.body["bad"]]) == (422, "bad_batch", [1])
    assert sent == [({SHARED: {"mailboxes": {**box(2)["mailboxes"], **box(1, CONFIRMED)["mailboxes"]}}}, 1)]
    # The file goes ahead of its batch, and only a 403 or a 409 takes it back. No record uses it, so it goes with the daily sweep (docs/删除.md)
    after = stored(ledger)
    assert after.pop("files") - before.pop("files") <= {hashlib.sha256(LATER).hexdigest()} and after == before

    monkeypatch.setenv("IMAP_MAILBOXES", "INBOX,Confirmed")                        # the folder has another name now
    mail(ADA, SHARED)
    assert subjects(ledger) == {SHARED: ["kept", "later", "secret"]}
    assert ledger.cursors[SHARED] == {"mailboxes": {**box(2)["mailboxes"], **box(1, "Confirmed")["mailboxes"]}}


def test_another_refusal_does_not_hide_a_protected_bookmark(ledger, mail, monkeypatch):
    """The server reads the records before it compares the bookmark. A mail it refuses made the page go one by one, without the bookmark."""
    c = ledger.client()
    mail(ADA, SHARED)
    opened(ledger.confirm, c, "inbound", source=SHARED).save([], {"id": 1})
    huge = b"Subject: huge\r\nTo: " + b"a@example.test, " * 40_000 + b"b@example.test\r\n\r\nx\r\n"
    monkeypatch.setattr(Mailbox, "mails", {**Mailbox.mails, 3: LATER, 4: huge, 5: LATER.replace(b"later", b"last")})
    before, sent = stored(ledger), arriving(ledger, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(imap_mail, "MAX_PAYLOAD_BYTES", 10**9)                           # the collector believes that it fits
        with pytest.raises(UploadError, match="bookmark_protected"):
            mail(ADA, SHARED)
        assert sent == [({SHARED: box(5)}, 3), ({SHARED: box(2)}, 1)]              # the page, then the first mail with the bookmark as it stands
        after = stored(ledger)
        assert {k: after[k] for k in ("bookmarks", "records", "batches")} == {k: before[k] for k in ("bookmarks", "records", "batches")}

        mail("bob@example.test", "mail:bob")                                       # without a protected stream only that one mail waits
        assert subjects(ledger)["mail:bob"] == ["kept", "last", "later", "secret"]
        entry = ledger.cursors["mail:bob"]["mailboxes"]["INBOX"]
        assert (entry["last_uid"], entry["ahead"], list(entry["stuck"])) == (3, 5, ["4"]) and "payload 太大" in entry["stuck"]["4"]
    mail("bob@example.test", "mail:bob")
    assert "huge" in subjects(ledger)["mail:bob"] and ledger.cursors["mail:bob"] == box(5)


@pytest.mark.parametrize("why", ["missing file", "too large"])
def test_a_page_that_only_needs_another_delivery_is_not_stopped(ledger, mail, monkeypatch, why):
    """The answers 409 and 422 also stand for these two. Every mail arrives, and none is called bad."""
    if why == "too large":
        to = b", ".join(b"a%d@example.test" % i for i in range(15_000))
        monkeypatch.setattr(Mailbox, "mails", {i: b"Subject: %d\r\nTo: %s\r\n\r\nx\r\n" % (i, to) for i in range(1, 21)})
    else:
        ledger.before_put = lambda: ledger.files.clear()                           # after the server was asked which files it has
    sent = arriving(ledger, monkeypatch)
    mail(ADA, SHARED)
    n = len(Mailbox.mails)
    assert sent == [({SHARED: box(n)}, n), *[({SHARED: box(0)}, 1)] * n, ({SHARED: box(n)}, 0)]
    assert len(subjects(ledger)[SHARED]) == n and len(ledger.files) == n and ledger.cursors[SHARED] == box(n)


class Screen:
    """What one round asks of Screenpipe. Only the table display_layout has rows."""

    def __init__(self) -> None:
        self.rows, self.off = [], False
        self.http = httpx.Client(base_url="http://screenpipe.invalid", transport=httpx.MockTransport(self.answer))

    def add(self) -> None:
        self.rows.append({"id": len(self.rows) + 1, "timestamp": f"2026-12-09T10:0{len(self.rows)}:00+00:00", "reason": "invented", "layout_json": "[]"})

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self.off:
            return httpx.Response(503)
        query = json.loads(request.content)["query"]
        if "_sqlx_migrations" in query:
            return httpx.Response(200, json=[{"born": "2026-12-08"}])
        if "min(id)" in query:
            return httpx.Response(200, json=[{"id": 1 if "display_layout" in query and self.rows else None}])
        past = int(query.partition("id > ")[2].split()[0]) if "FROM display_layout" in query else len(self.rows)
        return httpx.Response(200, json=self.rows[past:])


def test_screenpipe_stops_when_a_protected_bookmark_moved_under_it(ledger, monkeypatch):
    """It passes on the entries it does not know, so a protected stream next to it is no trouble, unless that stream moves while Screenpipe sends."""
    c, sp, source = ledger.client(), Screen(), screenpipe.SOURCE

    def slept(_seconds):
        raise Slept
    monkeypatch.setattr(screenpipe.time, "sleep", slept)

    def inbound(n: int) -> None:
        opened(ledger.confirm, c, "inbound", source=source).save([], {"id": n})

    def delivered(rows: int, position: int) -> bool:
        cursor = ledger.cursors[source]
        return sum(k[0] == source for k in ledger.rows) == cursor["display_layout_id"] == rows and cursor["inbound"]["id"] == position

    def one_round() -> None:
        with pytest.raises(Slept):
            screenpipe.run(sp.http, c)

    def overtaken(n: int) -> None:
        """The other stream moves to n while a batch is on its way. That batch is the last one, and leaves nothing."""
        then, puts = [], ledger.puts
        ledger.before_put = lambda: (inbound(n), then.append(stored(ledger)))
        with pytest.raises(UploadError) as e:
            screenpipe.run(sp.http, c)
        assert e.value.body == {"error": "bookmark_protected", "sources": [source]}
        assert stored(ledger) == then[0] and ledger.puts == puts + 2               # the other stream's batch, and one of Screenpipe

    sp.add()
    one_round()
    inbound(1)
    sp.add()
    one_round()
    assert delivered(2, 1)
    sp.add()
    overtaken(2)                                                                   # a page of a table
    assert delivered(2, 2)
    one_round()                                                                    # started again: reads the bookmark and goes on
    assert delivered(3, 2) and "late" not in ledger.cursors[source]

    sp.off = True
    overtaken(3)                                                                   # the note that Screenpipe does not answer
    one_round()
    assert delivered(3, 3) and "503" in ledger.cursors[source]["late"][screenpipe.WHOLE]["down"]["why"]
    sp.off = False
    sp.add()
    one_round()
    assert delivered(4, 3) and "late" not in ledger.cursors[source]
    assert saved_bookmark(c.exchange([source]), source)["inbound"]["conditional"] is True


# ───────────── misuse ─────────────

def test_save_takes_only_records_of_its_own_stream(ledger, tmp_path):
    c, found = ledger.client(), Found("account-1", "2026-01-01", lambda _: True)
    with pytest.raises(Pending) as e:
        open_stream(c, SOURCE, "history", found, DAY)
    ledger.confirm(*e.value.ask)
    s = open_stream(c, SOURCE, "history", found, DAY)
    good = {"source": SOURCE, "kind": "browser.history", "ext_id": s.ext_id(1), "t_event_ms": T, "payload": {"title": "x"}}
    for bad in ({**good, "ext_id": "1"}, {**good, "source": "mac-a:other"}, {k: v for k, v in good.items() if k != "ext_id"}):
        with pytest.raises(ValueError, match="ext_id"):
            s.save([bad], {"id": 1})
    for key in ("device", "account", "library", "past", CONDITIONAL, CONFIRMED):
        with pytest.raises(ValueError, match=key):
            s.save([good], {"id": 1, key: "me"})
    assert ledger.puts == 0 and s.save([good], {"id": 1})["new"] == 1 and s.save([], {"id": 2})["new"] == 0


def test_identity_bookmark_and_question_hold_nothing_readable(ledger, tmp_path):
    """All outlive an erasure. The account appears only where the contract puts it: in the source."""
    c, f = ledger.client(), library(tmp_path / "f", "2026-01-01 08:00", "a private title")
    ask = pending(ledger, c, f, "没有收过", account="ada@example.test", claim="new-source")
    ledger.confirm(*ask)
    collect(c, f, account="ada@example.test")
    kept = json.dumps([ledger.cursors[SOURCE], [k[2] for k in ledger.rows], ask[3]])
    assert not any(x in kept for x in ("ada", "Ada", "private", "2026-01-01", "device-a"))
    # without the token nobody can test a guess about the account against the bookmark
    assert ledger.cursors[SOURCE]["history"]["account"] not in {hashlib.sha256(x.encode()).hexdigest()[:32] for x in ("ada@example.test", SOURCE)}
    assert issubclass(Pending, NotNow)
