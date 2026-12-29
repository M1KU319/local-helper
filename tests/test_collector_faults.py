"""The four ways to sync when something fails between the source and the ledger (docs/collector-contract.md). No database. All data is invented.

Real: the four examples, the client, collectors/streams.py, the batch parser, the check of the bookmark, the version rules, the decisions.
Faked: the network (`Wire`) and storage (`Memory`, the ledger of tests/test_stream_identity.py). tests/test_collector_faults_ledger.py runs the same
tests, except the one about `Memory`, against the real service and a test database.

  env -i HOME=… TMPDIR=… PATH=/usr/bin:/bin PYTHONPATH=. python -m pytest --noconftest tests/test_collector_faults.py"""

from __future__ import annotations

import importlib.util
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_stream_identity import DAY, ROOT, SOURCE, A, B, Ledger, T, collect, counts, item, library, sql, start

from collectors.streams import OURS, Found, Pending, Stream, open_stream
from local_helper import client as client_module
from local_helper import ingest
from local_helper.authorization import ALLOW, DENY, HERE, RETAIN
from local_helper.client import Client, UploadError

MINUTE, H = 60_000, 3_600_000
NEVER = "0001-01-01T00:00:00+00:00"                                                # a time the server refuses
SPOILED = "unknown, 数不出来"                                                        # what a refused item says: the words of a loss nobody can count


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"faults_{name}", ROOT / "examples" / "collectors" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ids, window, cards, log = (load(n) for n in ("monotonic_ids", "time_window", "snapshot", "append_only"))


def iso(ms: int) -> str:
    return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)).isoformat()


# ───────────── one small source for each way to sync. Item i happened i minutes after T ─────────────
# spoil: the server refuses the item; `spoiled` is its name in `stuck`. leave: the way items leave this kind of source

class Rows:
    module, stream = ids, "tasks"

    def __init__(self, folder: Path) -> None:
        self.path = folder / "tasks.sqlite"
        sql(self.path, "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, done_ms, tz_offset_min INTEGER, title)")

    def put(self, i: int, text: str, late: int = 0) -> None:
        sql(self.path, f"INSERT INTO tasks VALUES ({i}, {T + i * MINUTE - late}, 0, '{text}')")

    def spoil(self, i: int) -> None:
        self.spoiled = str(i)
        sql(self.path, f"INSERT INTO tasks VALUES ({i}, 'never', 0, '{SPOILED}')")

    def mend(self, i: int, text: str) -> None:
        sql(self.path, f"UPDATE tasks SET done_ms = {T + i * MINUTE}, title = '{text}' WHERE id = {i}")

    def leave(self, i: int) -> None:
        """The app purges its oldest rows."""
        sql(self.path, f"DELETE FROM tasks WHERE id <= {i}")

    def sync(self, client: Client, hour: int) -> dict:
        return ids.sync(client, str(self.path), DAY)


class Visits:
    module, stream = window, "visits"

    def __init__(self, folder: Path) -> None:
        self.path, self.visits = folder / "visits.json", {}
        self.save()

    def save(self) -> None:
        self.path.write_text(json.dumps(list(self.visits.values())))

    def put(self, i: int, text: str, late: int = 0, updated: str = "") -> None:
        at = iso(T + i * MINUTE - late)
        self.visits[i] = {"id": str(i), "at": at, "updated_at": updated or at, "title": text, "minutes": 30}
        self.save()

    def spoil(self, i: int) -> None:
        self.spoiled = str(i)
        self.put(i, SPOILED, updated=NEVER)

    def mend(self, i: int, text: str) -> None:
        self.put(i, text, updated=iso(T + H))

    def leave(self, i: int) -> None:
        """The API says that the visit was deleted."""
        self.visits[i] |= {"deleted": True, "updated_at": iso(T + H + MINUTE)}
        self.save()

    def sync(self, client: Client, hour: int) -> dict:
        return window.sync(client, str(self.path), T + (2 + hour) * H, DAY)


class Cards:
    """Cards with an odd number are in a subfolder."""
    module, stream = cards, "cards"

    def __init__(self, folder: Path) -> None:
        self.path = folder / "cards"
        (self.path / "sub").mkdir(parents=True)

    def file(self, i: int) -> Path:
        return self.path / ("sub" if i % 2 else "") / f"{i}.json"

    def put(self, i: int, text: str, late: int = 0, updated: str = "") -> None:
        self.file(i).write_text(json.dumps({"name": text, "phone": "555-0100", "updated_at": updated or iso(T + i * MINUTE - late)}))

    def spoil(self, i: int) -> None:
        self.spoiled = self.file(i).relative_to(self.path).as_posix().removesuffix(".json")
        self.put(i, SPOILED, updated=NEVER)

    mend = put

    def leave(self, i: int) -> None:
        self.file(i).unlink()

    def sync(self, client: Client, hour: int) -> dict:
        return cards.sync(client, str(self.path), T + (2 + hour) * H, DAY)


class Lines:
    module, stream = log, "a.jsonl"

    def __init__(self, folder: Path) -> None:
        self.path = folder / "a.jsonl"
        self.path.write_bytes(b"")

    def put(self, i: int, text: str, late: int = 0, at: str = "") -> None:
        with open(self.path, "ab") as f:
            f.write(json.dumps({"id": str(i), "at": at or iso(T + i * MINUTE - late), "role": "user", "text": text}).encode() + b"\n")

    def spoil(self, i: int) -> None:
        self.spoiled = f"byte {self.path.stat().st_size}"
        self.put(i, SPOILED, at=NEVER)

    def mend(self, i: int, text: str) -> None:
        """A written line never changes: the correction is another line."""
        self.put(i, text, late=-H)

    def leave(self, i: int = 0) -> None:
        """Rotated: every line leaves with the old file."""
        self.path.rename(self.path.with_name("a.jsonl.1"))
        self.path.write_bytes(b"")

    def sync(self, client: Client, hour: int) -> dict:
        return log.sync(client, str(self.path), DAY)


MODES = {"monotonic_ids": Rows, "time_window": Visits, "snapshot": Cards, "append_only": Lines}
every_mode = pytest.mark.parametrize("name", MODES)
both_ways = pytest.mark.parametrize("guarded", [False, True], ids=["one process", "streams.py"])


# ───────────── the ledger and the way to it ─────────────

class Memory(Ledger):
    """Storage in memory that keeps everything the source said, also "still the same", as `record_seen` does: without it an older version
    that arrives late would become the current one. `test_the_storage_in_memory_follows_the_version_rules` checks it."""

    def __init__(self) -> None:
        super().__init__()
        self.history: dict[tuple, ingest.History] = {}
        self.told: dict[str, dict] = {}                                            # content → the record that said it first
        self.transport = httpx.MockTransport(self.answer)

    def number(self) -> int:
        self.n += 1
        return self.n

    def store(self, r: dict) -> str:
        files = sorted(ingest.canonical(b).decode() for b in r["blobs"])
        content = ingest.sha256_hex(ingest.canonical([r["payload"], r["gone"], str(r["t_event"]), str(r["t_event_end"]), r["tz_offset_min"], files]))
        self.told.setdefault(content, r)
        n = self.number()
        said = ingest.Said(r["t_captured"], n, content, n, "", "")
        noted, _ = self.history.setdefault(ingest.identity(r), ingest.History([])).add(said, self.number)
        return "new" if noted and said.own else "same"

    def versions(self, source: str) -> list[tuple[str, bool, dict]]:
        """(ext_id, gone, payload) of every stored version, the current one of an item last."""
        return [(x, self.told[s.content]["gone"], self.told[s.content]["payload"]) for (of, _, x), h in sorted(self.history.items()) if of == source
                for s in h.said if s.own]

    def cursor(self, source: str) -> dict:
        return json.loads(json.dumps(self.cursors.get(source) or {}))

    @contextmanager
    def failing(self):
        """The transaction is rolled back at its end."""
        self.fails = True
        try:
            yield
        finally:
            self.fails = False

    def allow(self, source: str, yes: bool) -> None:
        """The user's decision about this source."""
        self.decisions[source, RETAIN, HERE] = (ALLOW if yes else DENY, None)


@pytest.fixture()
def world() -> Memory:
    return Memory()


def is_batch(request: httpx.Request) -> bool:
    return request.url.path.startswith("/v1/batches/")


class Wire(httpx.BaseTransport):
    """The network of one collector. The first request that `when` picks meets `fault(send, request)` instead of the server."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner, self.batches, self.when, self.fault, self.after = inner, [], None, None, lambda: None

    def send(self, request: httpx.Request) -> httpx.Response:
        answer = self.inner.handle_request(request)
        answer.read()
        if is_batch(request):
            self.batches.append((request, answer))
        return answer

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.read()
        if self.when and self.when(request):
            self.when = None
            return self.fault(self.send, request)
        answer = self.send(request)
        self.after()
        return answer


class Guarded(Client):
    """An example on top of collectors/streams.py: its bookmark is replaced only if nobody else wrote it."""

    def __init__(self, real: Client, stream: Stream) -> None:
        self.http, self.headers, self.stream = real.http, real.headers, stream

    def exchange(self, sources: list[str]) -> dict:
        return {"sources": {self.stream.source: {"cursor": {self.stream.name: self.stream.state}}}}

    def upload(self, records: list[dict], *, cursors: dict) -> dict:
        return self.stream.save([{**r, "ext_id": self.stream.ext_id(r["ext_id"])} for r in records], cursors[self.stream.source][self.stream.name])


class Collector:
    """One example, its source, and its own wire to the ledger."""

    def __init__(self, world, monkeypatch, name: str, folder: Path, guarded: bool, device: str) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.world, self.monkeypatch, self.mode, self.guarded = world, monkeypatch, MODES[name](folder), guarded
        self.source, self.wire = f"mac:faults/{name}/{folder.name}", Wire(world.transport)
        self.client = Client(token=device, http=httpx.Client(base_url="http://testserver", transport=self.wire))

    def run(self, hour: int) -> dict:
        """Each run has its own time: two batches with the same bytes are one delivery for the server."""
        self.monkeypatch.setattr(self.mode.module, "SOURCE", self.source)
        self.monkeypatch.setattr(client_module, "time", SimpleNamespace(time=lambda: (T + (2 + hour) * H) / 1000))
        return self.mode.sync(Guarded(self.client, self.opened()) if self.guarded else self.client, hour)

    def opened(self) -> Stream:
        """The first run asks and the owner confirms. The examples check their positions themselves."""
        again = lambda: open_stream(self.client, self.source, self.mode.stream, Found("account-1", "library-1", lambda _: True), DAY)
        try:
            return again()
        except Pending as e:
            self.world.confirm(*e.ask)
            return again()

    def breaks(self, hour: int, fault, error: type[Exception], when=is_batch) -> None:
        self.wire.when, self.wire.fault = when, fault
        with pytest.raises(error):
            self.run(hour)
        assert self.wire.when is None                                              # the fault did happen

    def items(self) -> dict[str, list[str | None]]:
        """The text of every stored version of every item, None for a deletion, the current one last."""
        out: dict = {}
        for x, gone, payload in self.world.versions(self.source):
            out.setdefault(x.rpartition(":")[2].removeprefix("sub/"), []).append(None if gone else next(payload[k] for k in ("title", "name", "text") if k in payload))
        return out

    def bookmark(self) -> dict:
        """What the example wrote. Without what streams.py adds, and without the inode of the folder."""
        return {k: v for k, v in self.world.cursor(self.source).get(self.mode.stream, {}).items() if k not in (*OURS, "root")}

    def state(self) -> tuple:
        return self.items(), self.bookmark()

    def outcome(self) -> tuple:
        """(items, names in `stuck`, number in `lost`, whether it stands still)"""
        at = self.bookmark()
        return self.items(), set(at["stuck"]), at.get("lost", {}).get("n", 0), "down" in at


@pytest.fixture()
def collector(world, monkeypatch, tmp_path):
    return lambda name, guarded=False, at="one", device="device-a": Collector(world, monkeypatch, name, tmp_path / name / at, guarded, device)


# ───────────── the story most tests tell ─────────────

def begun(c: Collector) -> Collector:
    """Items 1 and 2 were delivered, 3 was refused. Since then: 3 and 2 were corrected, 4 and 5 are new, 1 left the source, 6 is refused."""
    c.mode.put(1, "one")
    c.mode.put(2, "two")
    c.mode.spoil(3)
    assert c.run(0)["new"] == 2
    c.mode.mend(3, "three")
    c.mode.mend(2, "two again")
    c.mode.put(4, "four")
    c.mode.leave(1)
    c.mode.put(5, "five")
    c.mode.spoil(6)
    return c


def want(c: Collector, **other) -> tuple:
    """The outcome of that story. The rows of `tasks` never change, so an edit is not looked for. A purge or a rotation is not a deletion.
    The broken line 3 left with the old file: it counts as lost although its correction arrived, so the number is an upper bound."""
    first = {"1": ["one"] if isinstance(c.mode, (Rows, Lines)) else ["one", None], "2": ["two"] if isinstance(c.mode, Rows) else ["two", "two again"]}
    return first | {"3": ["three"], "4": ["four"], "5": ["five"]} | other, {c.mode.spoiled}, int(isinstance(c.mode, Lines)), False


def unknown(lost: dict) -> bool:
    """The entry says that nobody knows how much was lost. Its field `unknown` decides (#26). An entry without the field can only say it in `why` (section 13):
    English in the examples, Chinese in streams.py. Only that reason is read, never `last` or an item."""
    if "unknown" in lost:
        return lost["unknown"] is True
    return any(words in lost["why"] for words in ("unknown", "数不出来"))


def test_the_storage_in_memory_follows_the_version_rules():
    """The examples of tests/vectors/versions.json, which the real ledger is checked against in tests/test_versions.py."""
    said = json.loads((ROOT / "tests" / "vectors" / "versions.json").read_text(encoding="utf-8"))
    for case in said["cases"]:
        memory, records = Memory(), [{**said["base"], **r} for r in case["records"]]
        memory.files |= set(said["files"])
        client = Client(token="device-a", http=httpx.Client(base_url="http://testserver", transport=memory.transport))
        new = [client.upload([r, {**r, "ext_id": f"other {n}"}])["new"] == 2 for n, r in enumerate(records)]      # no two batches are the same bytes
        stored, current = [v for v in memory.versions(said["base"]["source"]) if v[0] == said["base"]["ext_id"]], records[case["current"]]
        assert (new, len(stored), stored[-1][1:]) == (case["new"], case["versions"], (current.get("gone", False), current["payload"])), case["name"]


@pytest.mark.parametrize("name", ["snapshot", "append_only"])
def test_the_same_input_gives_one_device_the_same_bookmark(collector, name):
    """The other tests rely on this when they compare two collectors. Another device stores the same items, and its fingerprints are different."""
    one, again, other = collector(name), collector(name, at="again"), collector(name, at="other", device="device-b")
    for c in (one, again, other):
        c.mode.put(1, "one")
        c.run(0)
    assert one.state() == again.state() and other.items() == one.items() and other.bookmark() != one.bookmark()


# ───────────── the network and the server fail ─────────────

def never_sent(world, c):
    def fault(send, request):
        raise httpx.ConnectError("no connection")
    return fault


def answer_lost(world, c):
    def fault(send, request):
        send(request)
        raise httpx.ReadError("the answer is lost")
    return fault


def rolled_back(world, c):
    def fault(send, request):
        with world.failing():
            assert not is_batch(request) or send(request).status_code in (422, 500)
        return httpx.Response(500, json={"detail": "接口出错，原因在 data/logs/api.log"})
    return fault


def not_allowed(world, c):
    """From this request on. A batch with a bad line is refused for that line first, and the run ends at its next request."""
    def fault(send, request):
        world.allow(c.source, False)
        return send(request)
    return fault


@every_mode
@both_ways
@pytest.mark.parametrize("kind, error, arrived", [(never_sent, httpx.ConnectError, 0), (answer_lost, httpx.ReadError, 1), (rolled_back, UploadError, 0),
                                                  (not_allowed, UploadError, 0)], ids=lambda x: getattr(x, "__name__", None))
def test_a_run_that_breaks_at_any_request(world, collector, monkeypatch, name, guarded, kind, error, arrived):
    """Records and bookmark are those of the last request that took effect, never one without the other. The next run ends like one that was not broken:
    no version twice, one deletion, nothing set aside or lost because of the network or the permission."""
    monkeypatch.setattr(MODES[name].module, "PAGE", 2)
    whole = begun(collector(name, guarded, "whole"))
    trace = [whole.state()]                                                        # after 0, 1, 2, … requests
    whole.wire.after = lambda: trace.append(whole.state())
    whole.run(1)
    assert whole.outcome() == want(whole) and len(trace) > 4
    assert [a.status_code for _, a in whole.wire.batches].count(422) == 2          # items 3 and 6, each refused once by the server
    for k in range(len(trace) - 1):
        c, requests = begun(collector(name, guarded, f"{k}")), iter(range(99))
        c.breaks(1, kind(world, c), error, when=lambda _: next(requests) == k)
        assert c.state() == trace[k + arrived], k
        world.allow(c.source, True)
        c.run(2)
        assert c.outcome() == want(c), k


@every_mode
@both_ways
def test_batches_that_arrive_again_change_nothing(collector, monkeypatch, name, guarded):
    """Every batch of two runs once more, the last one first: the first receipt, and no old bookmark comes back. A refused one is refused again."""
    monkeypatch.setattr(MODES[name].module, "PAGE", 2)
    c = begun(collector(name, guarded))
    c.run(1)
    before, sent = c.state(), c.wire.batches[:]
    for request, first in reversed(sent):
        again = c.wire.send(request)
        assert (again.status_code, again.json()) == (first.status_code, {**first.json(), **({"status": "duplicate"} if first.status_code == 200 else {})})
        assert c.state() == before
    assert len(sent) > 4 and c.outcome() == want(c)


# ───────────── two writers ─────────────

def held_back(c: Collector, hour: int) -> httpx.Request:
    """The run gives up waiting while its first batch is still under way. Returns the batch."""
    under_way: list[httpx.Request] = []

    def fault(send, request):
        under_way.append(request)
        raise httpx.ReadTimeout("no answer")
    before = c.state()
    c.breaks(hour, fault, httpx.ReadTimeout)
    assert c.state() == before
    return under_way[0]


@every_mode
@both_ways
def test_a_batch_that_arrives_after_the_next_run(collector, monkeypatch, name, guarded):
    """A stale writer. streams.py: refused as a whole. The plain examples run as one process per source (section 6): the last writer wins, the position goes
    back, and the run after that sends again what is stored already. Only a snapshot, whose versions carry the time of the scan, keeps the earlier scan as well."""
    monkeypatch.setattr(MODES[name].module, "PAGE", 2)
    c = begun(collector(name, guarded))
    stale = held_back(c, 1)
    c.run(2)
    done = c.state()
    assert c.outcome() == want(c)
    answer, twice = c.wire.send(stale), {}
    if guarded:
        assert (answer.status_code, answer.json()) == (409, {"error": "bookmark_changed", "sources": [c.source]}) and c.state() == done
    else:
        twice = {"2": ["two", "two again", "two again"], "4": ["four", "four"]} if name == "snapshot" else {}
        assert answer.json()["new"] == len(twice) and c.bookmark() != done[1]
        assert {i: v[-1] for i, v in c.items().items()} == {i: v[-1] for i, v in done[0].items()}          # what a reader sees did not change
    assert c.run(3)["new"] == 0 and c.outcome() == want(c, **twice)


@both_ways
def test_limit_a_stale_snapshot_forgets_a_card(collector, guarded):
    """Why a source with two writers needs the condition: the stale bookmark does not list card 3, so its deletion is never noticed."""
    c = collector("snapshot", guarded)
    c.mode.put(1, "one")
    c.run(0)
    c.mode.put(2, "two")
    stale = held_back(c, 1)
    c.mode.put(3, "three")
    c.run(2)
    assert c.wire.send(stale).status_code == (409 if guarded else 200)
    c.mode.leave(3)
    c.run(3)
    assert c.items()["3"] == (["three", None] if guarded else ["three"])


# ───────────── bad, late and missing items ─────────────

@every_mode
@both_ways
def test_a_bad_item_blocks_nothing_and_is_corrected(collector, name, guarded):
    """The server names its line, stores nothing of that batch, and gets the others in the next one."""
    c = collector(name, guarded)
    c.mode.put(1, "one")
    c.mode.spoil(2)
    c.mode.put(3, "three")
    assert c.run(0) == {"new": 2, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
    (_, refused), (_, stored) = c.wire.batches
    assert refused.status_code == 422 and [b["line"] for b in refused.json()["bad"]] == [2 if name == "snapshot" else 3]      # cards go by name
    assert stored.json() == {"status": "stored", "records": 2, "new": 2, "same": 0, "refused": 0}
    good, why = {"1": ["one"], "3": ["three"]}, c.bookmark()["stuck"]
    assert c.items() == good and set(why) == {c.mode.spoiled} and DAY in why[c.mode.spoiled]

    c.run(1)                                                                       # tried again where it can still change
    assert [a.status_code for _, a in c.wire.batches[2:]] == ([200] if name == "append_only" else [422, 200])
    assert c.items() == good and c.bookmark()["stuck"] == why
    c.mode.mend(2, "two")
    assert c.run(2)["new"] == 1 and c.items() == good | {"2": ["two"]}
    assert set(c.bookmark()["stuck"]) == ({c.mode.spoiled} if name == "append_only" else set()) and "lost" not in c.bookmark()


@every_mode
def test_an_event_from_before_the_last_one(collector, name):
    c = collector(name)
    c.mode.put(5, "five")
    c.run(0)
    c.mode.put(6, "six", late=40 * MINUTE)
    assert c.run(1)["new"] == 1 and c.items() == {"5": ["five"], "6": ["six"]} and c.run(2)["new"] == 0


@pytest.mark.parametrize("name, says", [("time_window", lambda m, text, hour: m.put(1, text, updated=iso(T + hour * H))),
                                        ("append_only", lambda m, text, hour: m.put(1, text, late=-hour * H))], ids=["time_window", "append_only"])
def test_an_older_version_that_arrives_late_is_history(collector, name, says):
    """An API answers from a copy that is behind, or two programs write one log: the older version is stored and does not become current."""
    c = collector(name)
    for text, hour in (("new", 2), ("old", 1), ("new", 2)):
        says(c.mode, text, hour)
        c.run(hour)
    assert c.items() == {"1": ["old", "new"]}


@pytest.mark.parametrize("name", ["monotonic_ids", "time_window", "append_only"])
def test_an_item_that_is_only_missing_was_not_deleted(collector, name):
    """Purged, not in a complete answer any more, or not in the file any more. Both items were delivered, so none is lost. Only whether the old file got more
    lines is unknown. That is said, and the next run does not add to it."""
    c = collector(name)
    c.mode.put(1, "one")
    c.mode.put(2, "two")
    c.run(0)
    if name == "monotonic_ids":
        c.mode.leave(2)
    elif name == "time_window":
        c.mode.visits.clear()
        c.mode.save()
    else:
        c.mode.path.write_bytes(b"")
    told = []
    for hour in (1, 2):
        c.run(hour)
        assert c.items() == {"1": ["one"], "2": ["two"]}
        told.append(c.bookmark().get("lost"))
    assert told[0] == told[1] and (told[0] is not None and unknown(told[0]) if name == "append_only" else told[0] is None)


def test_a_card_that_goes_away_between_the_listing_and_the_reading(collector, monkeypatch):
    """Listed and not readable is not confirmed as deleted. The next complete listing confirms it: one deletion, and a loss for the card nobody ever read."""
    c, listing = collector("snapshot"), cards.scan
    c.mode.put(1, "one")
    c.mode.put(2, "two")
    c.run(0)
    c.mode.put(3, "three")

    def scan(folder: str) -> dict:
        found = listing(folder)
        c.mode.leave(1)
        c.mode.leave(3)
        return found
    with monkeypatch.context() as m:
        m.setattr(cards, "scan", scan)
        c.run(1)
    assert c.outcome() == ({"1": ["one"], "2": ["two"]}, {"sub/1", "sub/3"}, 0, False)
    for hour in (2, 3):
        c.run(hour)
        assert c.outcome() == ({"1": ["one", None], "2": ["two"]}, set(), 1, False)


# ───────────── the source cannot be read, or is another one ─────────────

@contextmanager
def instead(mode, put=lambda path: None):
    """The source is away, and `put` leaves something else in its place."""
    aside = mode.path.rename(mode.path.with_name("aside"))
    put(mode.path)
    yield
    if mode.path.is_dir():
        mode.path.rmdir()
    mode.path.unlink(missing_ok=True)
    aside.rename(mode.path)


@contextmanager
def partial(mode):
    """The subfolder cannot be listed. A careless scan would see the other cards only."""
    (mode.path / "sub").chmod(0)
    try:
        assert {p.name for p in mode.path.rglob("*.json")} == {"2.json", "4.json", "6.json"}
        yield
    finally:
        (mode.path / "sub").chmod(0o755)


@both_ways
@pytest.mark.parametrize("name, unreadable", [
    ("monotonic_ids", instead), ("monotonic_ids", lambda m: instead(m, lambda p: p.write_bytes(b"not a database" * 100))),
    ("time_window", instead), ("time_window", lambda m: instead(m, lambda p: p.write_text('[{"id": "1", "at"'))),
    ("time_window", lambda m: instead(m, lambda p: p.write_text('{"error": "rate limited"}'))),
    ("snapshot", instead), ("snapshot", lambda m: instead(m, Path.mkdir)), ("snapshot", partial), ("append_only", instead),
], ids=["no library", "no database", "no answer", "half an answer", "an error message", "no folder", "an empty folder in its place", "a partial listing", "no file"])
def test_a_source_that_cannot_be_read_deletes_nothing(world, collector, name, unreadable, guarded):
    """Also while the report itself is lost. When the source is back, the one item that did leave is the only deletion."""
    c = begun(collector(name, guarded))
    items, at = c.state()
    with unreadable(c.mode):
        c.breaks(1, never_sent(world, c), httpx.ConnectError)
        assert c.state() == (items, at)
        for hour in (2, 3):
            with pytest.raises(SystemExit):
                c.run(hour)
            now = c.bookmark()
            assert now.pop("down")["day"] == DAY and (c.items(), now) == (items, at)
    c.run(4)
    assert c.outcome() == want(c)


class Listing:
    """What os.scandir returns, with other entries."""

    def __init__(self, entries: list) -> None:
        self.entries = iter(entries)

    def __enter__(self):
        return self

    def __exit__(self, *_) -> None:
        pass

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.entries)


@contextmanager
def untyped(mode):
    """The folder lists `sub`, and every question what it is fails. Only the answer of the system is faked: `sub` is a folder as before, and its cards can be read."""
    scandir, lstat, sub = os.scandir, os.lstat, str(mode.path / "sub")

    def denied(*_, **__):
        raise PermissionError(13, "Permission denied")
    unsure = SimpleNamespace(name="sub", path=sub, is_dir=denied, is_file=denied, is_symlink=denied, stat=denied)

    def listing(path="."):
        with scandir(path) as entries:
            return Listing([unsure if e.path == sub else e for e in entries])
    with pytest.MonkeyPatch.context() as m:
        m.setattr(os, "scandir", listing)
        m.setattr(os, "lstat", lambda path, **more: denied() if path == sub or str(path) == sub else lstat(path, **more))
        yield


@contextmanager
def linked(mode, name: str, to: str = "aside"):
    """`name` was moved out of the folder, and a link stands in its place: to what was moved, or to nothing."""
    place = mode.path / name
    aside = place.rename(mode.path.with_name("aside"))
    place.symlink_to(mode.path.with_name(to))
    yield
    place.unlink()
    aside.rename(place)


@both_ways
@pytest.mark.parametrize("hidden", [untyped, lambda m: linked(m, "sub"), lambda m: linked(m, "sub", "nothing"), lambda m: linked(m, "sub/3.json")],
                         ids=["a type that cannot be read", "a link to the subfolder", "a link to nothing", "a link to a card"])
def test_a_listing_that_may_hide_cards_deletes_nothing(collector, hidden, guarded):
    """`sub` is not known to be a folder, or it is a link, and links are not followed: its cards 3 and 5 may still exist. Nothing is sent, also not for the cards
    beside it, and only `down` is added to the bookmark. When `sub` is back, 3 and 5 are the versions they were, and what did change is found, once."""
    c = collector("snapshot", guarded)
    for i, text in enumerate(("one", "two", "three", "four", "five"), 1):
        c.mode.put(i, text)
    (c.mode.path / ".DS_Store").write_bytes(b"no card")                            # other files and empty folders hide nothing
    (c.mode.path / "sub" / "empty").mkdir()
    assert c.run(0)["new"] == 5
    items, at = c.state()
    c.mode.leave(1)
    c.mode.leave(4)
    c.mode.put(2, "two again")
    c.mode.put(6, "six")
    with hidden(c.mode):
        downs = []
        for hour in (1, 2):
            with pytest.raises(SystemExit):
                c.run(hour)
            now = c.bookmark()
            downs.append(now.pop("down"))
            assert (c.items(), now) == (items, at)
        assert downs[0] == downs[1] == {"day": DAY, "why": downs[0]["why"]}
    assert c.run(3) == {"new": 4, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    done = {"1": ["one", None], "2": ["two", "two again"], "3": ["three"], "4": ["four", None], "5": ["five"], "6": ["six"]}
    assert c.outcome() == (done, set(), 0, False) and c.run(4)["new"] == 0

    # the whole subfolder is really gone
    c.mode.leave(3)
    c.mode.leave(5)
    (c.mode.path / "sub" / "empty").rmdir()
    (c.mode.path / "sub").rmdir()
    assert c.run(5)["new"] == 2 and c.outcome() == (done | {"3": ["three", None], "5": ["five", None]}, set(), 0, False)


def test_a_library_replaced_between_two_pages(collector, monkeypatch):
    """The next page is not read from it: its row 2 is another one than the row at the bookmark."""
    monkeypatch.setattr(ids, "PAGE", 2)
    c = collector("monotonic_ids")
    for i in range(1, 5):
        c.mode.put(i, f"old {i}")

    def replace() -> None:
        if c.wire.batches and c.mode.path.exists():
            c.wire.after = lambda: None
            c.mode.path.unlink()
            c.mode.__init__(c.mode.path.parent)
            for i in range(1, 5):
                c.mode.put(i, f"new {i}", late=-H)
    c.wire.after = replace
    with pytest.raises(SystemExit, match="started again"):
        c.run(0)
    assert c.items() == {"1": ["old 1"], "2": ["old 2"]} and c.bookmark()["id"] == 2 and "down" in c.bookmark()


def test_a_folder_replaced_during_the_listing(collector, monkeypatch):
    c, listing = collector("snapshot"), cards.scan
    c.mode.put(1, "one")
    c.mode.put(2, "two")
    c.run(0)
    items, at = c.state()

    def scan(folder: str) -> dict:
        c.mode.path.rename(c.mode.path.with_name("aside"))
        c.mode.path.mkdir()
        return listing(folder)
    monkeypatch.setattr(cards, "scan", scan)
    with pytest.raises(SystemExit, match="not the folder read before"):
        c.run(1)
    now = c.bookmark()
    assert now.pop("down") and (c.items(), now) == (items, at)


@pytest.mark.parametrize("kind, error, sent_again", [(never_sent, httpx.ConnectError, 1), (answer_lost, httpx.ReadError, 0)], ids=["never sent", "answer lost"])
def test_a_new_library_is_entered_once(world, collector, tmp_path, kind, error, sent_again):
    """streams.py: the first batch after the change breaks. The old library is left once, and that nobody can say how much was lost stays written."""
    c, f = collector("monotonic_ids"), library(tmp_path / "f", A, "a1", "a2")
    start(world.confirm, c.client, f)
    library(f, B, "b1")
    c.wire.when, c.wire.fault = is_batch, kind(world, c)
    with pytest.raises(error):
        collect(c.client, f)
    assert counts(collect(c.client, f)) == (sent_again, 0, 0)
    entry = world.cursor(SOURCE)["history"]
    assert (entry["id"], len(entry["past"])) == (1, 1) and unknown(entry["lost"])
    assert sorted((x, p["title"]) for x, _, p in world.versions(SOURCE)) == sorted([(item(A, 1)[1], "a1"), (item(A, 2)[1], "a2"), (item(B, 1)[1], "b1")])


def test_a_library_replaced_after_the_stream_was_opened(world, collector, tmp_path):
    """What was read from the old one is delivered as the old one's. The next run enters the new one from its start."""
    c, f = collector("monotonic_ids"), library(tmp_path / "f", A, "a1")
    start(world.confirm, c.client, f)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 9}, 'a2')")
    assert counts(collect(c.client, f, meanwhile=lambda: library(f, B, "b1", "b2"))) == (1, 0, 0) == counts(collect(c.client, f, page=1))
    assert counts(collect(c.client, f)) == (1, 0, 0)
    assert dict((x, p["title"]) for x, _, p in world.versions(SOURCE)) == {item(b, n)[1]: f"{t}{n}" for b, t in ((A, "a"), (B, "b")) for n in (1, 2)}


# ───────────── independent sources ─────────────

@every_mode
def test_a_refused_source_leaves_the_others_alone(world, collector, name):
    """Four collectors deliver to one ledger, and one of them loses its permission: the others end as if they were alone."""
    all_ = {n: begun(collector(n)) for n in MODES}
    before = all_[name].state()
    world.allow(all_[name].source, False)
    for n, c in all_.items():
        if n != name:
            c.run(1)
            continue
        with pytest.raises(UploadError) as e:
            c.run(1)
        assert (e.value.status, e.value.body["error"]) == (403, "not_authorized")
    world.allow(all_[name].source, True)
    assert all_[name].state() == before and all(c.outcome() == want(c) for n, c in all_.items() if n != name)
    all_[name].run(2)
    assert all(c.outcome() == want(c) for c in all_.values())


# ───────────── what can no longer be read ─────────────
# Each story returns what the ledger must hold after the next run, and the numbers `lost` may give: at least what really was lost, at most what the source gives
# reason to count. If the first cannot be known, the numbers are too small and the entry has to say so

def purged(c: Collector) -> tuple[dict, range]:
    """Rows 2 and 5 were never read. 3 and 4 were never used, and nothing shows that."""
    c.mode.put(1, "one")
    c.run(0)
    c.mode.put(2, "two")
    c.mode.put(5, "five")
    c.mode.leave(5)
    c.mode.put(6, "six")
    return {"1": ["one"], "6": ["six"]}, range(2, 5)


def refused_then_gone(c: Collector) -> tuple[dict, range]:
    c.mode.put(1, "one")
    c.mode.spoil(2)
    c.run(0)
    if isinstance(c.mode, Visits):
        del c.mode.visits[2]
        c.mode.save()
    else:
        c.mode.leave(2)
    c.mode.put(6, "six")
    return {"1": ["one"], "6": ["six"]}, range(1, 2)


def rotated_twice(c: Collector) -> tuple[dict, range]:
    """Lines 2, 3 and 4 are gone with the file they were in: 2 was refused, 3 and 4 were never read. Line 5 was not read either and is still in `a.jsonl.1`.
    The collector knows of line 2 only. It may count the rest as one, so no number it can give reaches 3: it has to say that the number is not the whole loss."""
    c.mode.put(1, "one")
    c.mode.spoil(2)
    c.run(0)
    for i in (3, 4):
        c.mode.put(i, "never read")
    c.mode.leave()
    c.mode.put(5, "five")
    c.mode.leave()
    assert [json.loads(line)["id"] for line in c.mode.path.with_name("a.jsonl.1").read_bytes().splitlines()] == ["5"]
    c.mode.put(6, "six")
    return {"1": ["one"], "5": ["five"], "6": ["six"]}, range(1, 3)


@pytest.mark.parametrize("name, story", [("monotonic_ids", purged), ("time_window", refused_then_gone), ("snapshot", refused_then_gone), ("append_only", rotated_twice)],
                         ids=list(MODES))
@pytest.mark.parametrize("kind, error", [(never_sent, httpx.ConnectError), (answer_lost, httpx.ReadError)], ids=["never sent", "answer lost"])
def test_a_loss_is_counted_once(world, collector, name, story, kind, error):
    """What can still be read arrives, once. The number is an upper bound, or the entry says that it is unknown, and only then. After an interruption at any
    batch, and after one more run, the entry is that of a collector that was not interrupted."""
    whole = collector(name, at="whole")
    items, numbers = story(whole)
    before = len(whole.wire.batches)
    whole.run(1)
    lost = whole.bookmark()["lost"]
    assert whole.outcome() == (items, set(), lost["n"], False) and lost["n"] in numbers, (whole.items(), lost)
    assert unknown(lost) == (name == "append_only") and SPOILED not in json.dumps(lost, ensure_ascii=False), lost
    for k in range(len(whole.wire.batches) - before):
        c, batches = collector(name, at=f"{k}"), iter(range(99))
        story(c)
        c.breaks(1, kind(world, c), error, when=lambda r: is_batch(r) and next(batches) == k)
        for hour in (2, 3):
            assert c.run(hour)["lost"] == lost["n"] and c.bookmark()["lost"] == lost and c.outcome() == (items, set(), lost["n"], False), (k, hour)


# ───────────── defects of the examples that these tests found ─────────────
# They fail with the examples from before #26, and so does test_a_loss_is_counted_once for append_only

def test_lines_added_to_a_file_that_was_empty_are_recovered(collector):
    """The new file was still empty when it was read after a rotation. It got line 2 and was rotated too. An offset of 0 does not mean that `a.jsonl.1` was read:
    line 2 is there and has to be delivered. To count it as lost is not enough. Whether another file came between the two cannot be seen, so `lost` is not judged."""
    c = collector("append_only")
    c.mode.put(1, "one")
    c.run(0)
    c.mode.leave()
    c.run(1)
    assert c.bookmark()["offset"] == 0 and "lost" not in c.bookmark()
    c.mode.put(2, "two")
    c.mode.leave()
    c.mode.put(3, "three")
    c.run(2)
    done = c.state()
    assert c.items() == {"1": ["one"], "2": ["two"], "3": ["three"]} and not c.bookmark()["stuck"], done
    c.run(3)
    assert c.state() == done


def test_an_unknown_loss_stays_unknown_next_to_a_broken_line(collector):
    """`lost` is a total. Once a part of it is unknown, a broken line that is known to be lost adds one and does not make the total a known number: neither line 2,
    lost together with the unknown part, nor line 7, lost with a later file that was read to its end."""
    c = collector("append_only")
    items, _ = rotated_twice(c)
    c.mode.spoil(7)
    c.run(1)
    first = c.bookmark()["lost"]
    assert c.outcome() == (items, {c.mode.spoiled}, first["n"], False) and unknown(first), (c.items(), first)
    c.mode.leave()
    c.mode.put(8, "eight")
    c.run(2)
    lost = c.bookmark()["lost"]
    assert c.outcome() == (items | {"8": ["eight"]}, set(), first["n"] + 1, False) and unknown(lost), (c.items(), lost)


def test_one_time_that_cannot_be_read_does_not_stop_the_window(collector):
    """Section 10: one bad item never blocks the others. `time_window.py` reads every `at` before it looks at a single visit, so one without an offset stops all."""
    c = collector("time_window")
    c.mode.put(1, "one")
    c.mode.put(2, "two")
    c.mode.visits[2]["at"] = "2026-12-09T10:02:00"
    c.mode.save()
    try:
        c.run(0)
    except SystemExit as e:
        pytest.fail(f"{e}. Delivered: {c.items()}")
    assert c.outcome() == ({"1": ["one"]}, {"2"}, 0, False)
