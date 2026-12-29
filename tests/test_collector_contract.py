"""docs/collector-contract.md and examples/collectors/, checked against the real service and a real test database.

The JSON blocks and the failure table are read from the page and run, so the page cannot drift from the code.
All data is invented."""

from __future__ import annotations

import gzip
import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import uvicorn
from conftest import ms
from test_secretary import Lh

from local_helper import auth, authorization, erase, ingest
from local_helper.authorization import ACCESS, ALLOW, ANY, DENY, HERE, RETAIN, REVOKE
from local_helper.client import Client, UploadError, bookmark_version
from local_helper.erase import Scope

ROOT = Path(__file__).parents[1]
PAGE = (ROOT / "docs" / "collector-contract.md").read_text(encoding="utf-8")
SCRIPTS = ROOT / "examples" / "collectors"
BLOCKS = dict(re.findall(r"<!-- example: ([\w-]+) -->\n```jsonl?\n(.*?)\n```", PAGE, re.S))
CONTACTS = "mac:example-contacts"
DAY = "2026-12-09"
H = 3_600_000


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"example_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ids, window, cards, log = (load(n) for n in ("monotonic_ids", "time_window", "snapshot", "append_only"))


def rows(env, source: str) -> list[dict]:
    """Every ledger row of a source, in the order of the item and its versions. Times in milliseconds."""
    with env.pool.connection() as conn:
        return conn.execute("SELECT seq, kind, ext_id, gone, payload, (extract(epoch FROM t_event) * 1000)::bigint AS t_event, tz_offset_min,"
                            " (extract(epoch FROM t_captured) * 1000)::bigint AS t_captured, erased_by FROM records"
                            " WHERE source_id = %s ORDER BY kind, ext_id, records.t_captured, seq", (source,)).fetchall()


def said(env, source: str, *, captured: bool = True) -> list[tuple]:
    """What the ledger holds, without row numbers: two sources that were told the same compare equal."""
    return [(r["kind"], r["ext_id"], r["gone"], r["payload"], r["t_event"], r["tz_offset_min"], *([r["t_captured"]] if captured else []))
            for r in rows(env, source)]


def current(env, source: str) -> dict[str, dict]:
    """The items a reader sees: the current version of each, without the deleted ones."""
    return {r["ext_id"]: r["payload"] for r in env.r.get("/v1/records", source=source, limit=1000)["records"]}


def entry(env, source: str) -> dict | None:
    return env.w.exchange([source])["sources"][source]


def kept(env, source: str) -> dict | None:
    """The row the server keeps about a source, read from the table itself: the answer may withhold it."""
    return env.scalar("SELECT to_jsonb(s) FROM sources s WHERE source_id = %s", source)


def collector(env) -> str:
    """The device that delivers in these tests."""
    return env.scalar("SELECT device_id FROM tokens WHERE token_sha256 = %s",
                      hashlib.sha256(env.w.headers["Authorization"].removeprefix("Bearer ").encode()).hexdigest())


def bookmark(env, source: str):
    return (entry(env, source) or {}).get("cursor")


def of_status(env, source: str) -> dict:
    return next(s for s in env.w.status()["sources"] if s["source_id"] == source)


def decide(env, source: str, activity: str, party: str, effect: str) -> None:
    """The user's decision about one source. The tests start with every source approved (conftest.py)."""
    with env.pool.connection() as conn:
        authorization.decide(conn, source, activity, party, effect)


def rec(source: str = "mac:example", kind: str = "item", ext_id: object = "a", t: int = 1796810400000, **over) -> dict:
    return {"source": source, "kind": kind, "ext_id": ext_id, "t_event_ms": t, "t_captured_ms": t, "payload": {"text": "one"}, **over}


# ───────────── the page ─────────────

def test_every_json_block_is_run():
    """Every fenced JSON block has a name, parses with the server's own parser, and is used by a test below."""
    assert PAGE.count("```json") == len(BLOCKS)
    assert set(BLOCKS) == {"batch", "receipt", "exchange", "withheld", "conditional", "bookmark", "observed", "observed-shared", "empty-scan", "source-deletion", "unreadable", "unreadable-item",
                           "erased-resend", "erased-receipt"}
    used = Path(__file__).read_text(encoding="utf-8").split("\ndef test_four_situations(")[1]
    for name, text in BLOCKS.items():
        assert f'send("{name}")' in used or f'BLOCKS["{name}"]' in used, name
        if "local_helper_batch" in text:
            batch = ingest.parse_batch(text.encode(), 1 << 20)
            assert batch.header["cursors"] and all(r["ext_id"] and r["t_captured"] for r in batch.records)
            assert (set(batch.header["if_cursors"]) == set(batch.header["cursors"])) == (name == "conditional")
        else:
            json.loads(text)


def test_the_page_names_real_tests_and_files():
    named = re.findall(r"`(?:(tests/\w+\.py)::)?(test_\w+)`", PAGE.split("## 12.")[1].split("## 13.")[0])
    assert len(named) > 15
    for file, test in named:
        text = (ROOT / (file or "tests/test_collector_contract.py")).read_text(encoding="utf-8")
        assert f"\ndef {test}(" in text, (file, test)
    for link in re.findall(r"\]\(([^)#]+)[^)]*\)", PAGE):
        assert link.startswith("https://github.com/") or (ROOT / "docs" / link).exists(), link


def test_examples_declare_their_source():
    """The declaration on the page is the one at the top of each example, and an example needs nothing but functions."""
    wanted = re.findall(r"^\| (\w+) \| ", PAGE.split("## 2.")[1].split("## 3.")[0], re.M)[1:]
    assert wanted == ["Reads", "Permission", "Backfill", "Identity", "Modification", "Deletion", "Time", "Cost", "Upstream"]
    files = sorted(SCRIPTS.glob("*.py"))
    assert [f.name for f in files] == ["append_only.py", "monotonic_ids.py", "snapshot.py", "time_window.py"]
    for f, module in zip(files, (log, ids, cards, window)):
        assert re.findall(r"^  (\w+) {2,}\S", module.__doc__.split("Declaration\n")[1].split("\n\n")[0], re.M) == wanted, f.name
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"^\s*class ", text, re.M) and re.findall(r"^from local_helper\S* import", text, re.M) == ["from local_helper.client import"]


def test_four_situations(env):
    """The batches of the page, sent byte for byte in the order of the page: one source, four situations that look alike."""
    def send(name: str) -> dict:
        return env.w.put_batch((BLOCKS[name] + "\n").encode())

    def position() -> dict:
        return bookmark(env, CONTACTS)["cards"]

    def found(name: str) -> int:
        env.project()
        return len(env.r.get("/v1/search", q=name, mode="keyword")["results"])

    assert send("batch") == json.loads(BLOCKS["receipt"])
    first, received = said(env, CONTACTS), entry(env, CONTACTS)["last_received"]
    assert set(current(env, CONTACTS)) == {"c-1", "c-2"} and found("Ben") == 1

    answer = env.w.exchange(json.loads(BLOCKS["exchange"])["sources"])["sources"]
    assert set(answer[CONTACTS]) == {"cursor", "last_received", "last_event", "record_count"} and answer["mac:never-seen"] is None

    # empty scan: no record, the bookmark and last_received move
    assert send("empty-scan") == {"status": "stored", "records": 0, "new": 0, "same": 0, "refused": 0}
    assert said(env, CONTACTS) == first and position()["scan_ms"] == 1796814000000
    assert entry(env, CONTACTS)["last_received"] > received and of_status(env, CONTACTS)["stuck"] == []

    # deleted at the source: one more version, gone from search, the history stays readable
    assert send("source-deletion")["new"] == 1
    assert [(r["gone"], r["payload"].get("name")) for r in rows(env, CONTACTS) if r["ext_id"] == "c-2"] == [(False, "Ben Example"), (True, None)]
    assert set(current(env, CONTACTS)) == {"c-1"} and found("Ben") == 0
    old = next(r["seq"] for r in rows(env, CONTACTS) if r["ext_id"] == "c-2")
    assert env.r.get(f"/v1/records/{old}")["payload"]["name"] == "Ben Example"

    # unreadable: nothing in the ledger, the position stays, the problem is shown
    before, at, received = said(env, CONTACTS), position(), entry(env, CONTACTS)["last_received"]
    assert send("unreadable")["records"] == 0
    assert said(env, CONTACTS) == before and {k: v for k, v in position().items() if k != "down"} == at
    assert of_status(env, CONTACTS)["stuck"] == ["cards 整个停住了（2026-12-09 起）：cannot list the folder: PermissionError"]
    # section 13: a failure report counts as fresh, and the status does not show the scanned range
    assert entry(env, CONTACTS)["last_received"] > received and of_status(env, CONTACTS)["stale"] is False
    assert "scan_ms" not in json.dumps(of_status(env, CONTACTS), default=str)

    # one unreadable item: the others go on, the item itself is not deleted
    assert send("unreadable-item")["new"] == 1
    assert set(current(env, CONTACTS)) == {"c-1", "c-3"}
    assert of_status(env, CONTACTS)["stuck"] == ["cards c-1：PermissionError (since 2026-12-09)"]

    # erased by the user: the row keeps its identity without content, a new delivery is refused, the bookmark moves on
    t = datetime.fromtimestamp(1796823000, timezone.utc)
    report = erase.execute(env.pool, env.ctx.blobs, Scope(t, t.replace(second=t.second + 1), source=CONTACTS), by="test", screenpipe=None)
    assert report["records"] == {"contact": 1} and position()["scan_ms"] == 1796824800000
    assert send("erased-resend") == json.loads(BLOCKS["erased-receipt"])
    erased = [r for r in rows(env, CONTACTS) if r["ext_id"] == "c-3"]
    assert erased and all(r["erased_by"] and r["payload"] == {} for r in erased)
    assert set(current(env, CONTACTS)) == {"c-1"} and found("Cleo") == 0
    assert env.r.get(f"/v1/records/{erased[0]['seq']}")["erased_by"] == erased[0]["erased_by"]
    assert position()["scan_ms"] == 1796828400000 and of_status(env, CONTACTS)["stuck"] == []


def test_a_withheld_bookmark(env):
    """The two answers of the page to the same question: before and after the user closes one source to this device."""
    env.w.put_batch((BLOCKS["batch"] + "\n").encode())
    question = json.loads(BLOCKS["exchange"])["sources"]
    before, row, me = env.w.exchange(question), kept(env, CONTACTS), collector(env)
    assert before["denied"] == [] and before["sources"][CONTACTS]["cursor"] == row["cursor"] and before["sources"]["mac:never-seen"] is None

    decide(env, CONTACTS, ACCESS, me, REVOKE)
    answer = env.w.exchange(question)
    assert answer.pop("server_time_ms") and json.loads(json.dumps(answer).replace(me, "dev_example")) == json.loads(BLOCKS["withheld"])
    with pytest.raises(UploadError) as e:                                   # a position from the start does not replace the saved one
        env.w.put_batch((BLOCKS["empty-scan"] + "\n").encode())
    assert (e.value.status, e.value.body) == (403, {"error": "not_authorized", "denied": answer["denied"]})
    assert kept(env, CONTACTS) == row

    decide(env, CONTACTS, ACCESS, me, ALLOW)
    assert env.w.exchange(question)["sources"] == before["sources"]


def test_a_conditional_bookmark(env):
    """The batch of the page starts a source. The same version again, in another batch, is refused as a whole. Without a condition the last writer wins only
    where no entry says `conditional`."""
    s, raw = "mac:example-tasks", (BLOCKS["conditional"] + "\n").encode()
    assert env.w.exchange([s])["if_cursors"] == json.loads(BLOCKS["conditional"])["if_cursors"]
    assert env.w.put_batch(raw)["status"] == "stored" and bookmark(env, s) == {"tasks": {"id": 57, "conditional": True}}
    row = kept(env, s)
    with pytest.raises(UploadError) as e:
        env.w.put_batch(raw.replace(b'"id":57', b'"id":60'))
    assert e.value.status == 409 and e.value.body == {"error": "bookmark_changed", "sources": [s]} and kept(env, s) == row

    def replace(entry: dict | None) -> None:
        env.w.upload([], cursors={s: entry}, if_cursors={s: bookmark_version(env.w.exchange([s]), s)})
    replace({"tasks": {"id": 60, "conditional": True}})
    for given in ({"tasks": {"id": 1}}, None):
        with pytest.raises(UploadError) as e:
            env.w.upload([], cursors={s: given})
        assert e.value.body == {"error": "bookmark_protected", "sources": [s]} and bookmark(env, s) == {"tasks": {"id": 60, "conditional": True}}
    env.w.upload([], cursors={s: {**bookmark(env, s), "notes": {"id": 1}}})         # carried along unchanged
    replace(None)                                                                  # a reset on purpose
    assert entry(env, s)["cursor"] is None
    for n in (9, 1):
        env.w.upload([], cursors={s: {"tasks": {"id": n}}})
        assert bookmark(env, s) == {"tasks": {"id": n}}


def test_reported_problems_are_shown(env):
    env.w.upload([], cursors={"mac:example-tasks": json.loads(BLOCKS["bookmark"])})
    s = of_status(env, "mac:example-tasks")
    assert s["stuck"] == ["tasks 整个停住了（2026-12-09 起）：cannot read the library", "tasks 42：no usable time (since 2026-12-08)"]
    assert s["lost"] == ["tasks 丢了 3 个，最后一个是第 41 个（2026-12-09）：purged by the app before they were read"]


def test_observed(env):
    """Stored with the bookmark, shown as coverage, and never as a problem. The old names next to it keep their meaning."""
    env.w.upload([], cursors={"mac:example-browser": json.loads(BLOCKS["observed"])})
    item, = env.r.get("/v1/coverage", source="mac:example-browser")["items"]
    scan, = item["scans"]
    assert (item["kind"], item["records"], scan["result"], scan["available"], scan["stuck_items"]) == ("example.visit", 0, "read", 120, 1)
    assert [g["state"] for g in scan["gaps"]] == ["lost", "pending"] and len(scan["observed"]) == 3
    s = of_status(env, "mac:example-browser")
    assert s["stuck"] == ["history 42：no usable time (since 2026-12-08)"] and s["lost"] == []


def test_observed_in_a_shared_entry(env):
    """One scan for each stream, also after the next heartbeat. The status shows `late` and `lost` as it did without `observed`."""
    source, cursor = "mac:example-tables", json.loads(BLOCKS["observed-shared"])
    env.w.upload([], cursors={source: {k: v for k, v in cursor.items() if k != "observed"}})
    before = of_status(env, source)
    assert env.r.get("/v1/coverage", source=source)["items"] == [] and len(before["stuck"]) == len(before["lost"]) == 1
    for later in (0, H):
        for said_ in cursor["observed"].values():
            said_["tried_ms"] += later
        cursor["observed"]["visit_id"]["read_ms"] += later
        env.w.upload([], cursors={source: cursor})
        mark, visit = env.r.get("/v1/coverage", source=source)["items"]
        (m,), (v,) = mark["scans"], visit["scans"]
        assert (mark["kind"], m["result"], m["stuck_items"], m["lost_items"], m["observed"]) == ("example.mark", "partial", 1, 0, None)
        assert (visit["kind"], v["result"], v["stuck_items"], v["lost_items"], v["stopped"]) == ("example.visit", "read", 0, None, False)
        assert len(v["observed"]) == 2 and [(g["state"], g["count"]) for g in v["gaps"]] == [("lost", None)]
        assert not [x for x in ("visit_id", "mark_id", "purged", "no usable time") if x in repr([mark, visit])]
        now = of_status(env, source)
        assert (now["stuck"], now["lost"]) == (before["stuck"], before["lost"])


def test_lost_needs_a_number_and_a_day(env, tmp_path):
    """The secretary's health check compares the number and the day. Section 6: if the total is not known, a mark says so, and `n` stays a number."""
    lh = Lh(env, tmp_path)
    try:
        def told(lost: dict) -> list:
            env.w.upload([], cursors={"mac:example-tasks": {"tasks": {"lost": lost}}})
            return [text for key, text, _ in lh.app.health.run(lh.app, datetime.now(timezone.utc))[3] if key == "lost:mac:example-tasks"]
        today = str(datetime.now().astimezone().date())
        good = {"n": 3, "last": 41, "why": "purged", "day": today}
        assert len(told(good)) == 1 and "3" in told(good)[0]
        with pytest.raises(TypeError):
            told({**good, "n": "unknown"})
        with pytest.raises(KeyError):
            told({k: v for k, v in good.items() if k != "day"})
    finally:
        lh.stop()


# ───────────── identity, time, bookmark, authorization ─────────────

def test_identity(env):
    # a source name: 1 to 200 ASCII letters, digits and _.:@+-/
    env.w.upload([rec(source=s, ext_id=1) for s in ("a", "Z9_.:@+-/", "s" * 200)])
    for bad in ("", "s" * 201, "mac:caf\u00e9", "mac:my app"):
        with pytest.raises(UploadError) as e:
            env.w.upload([rec(source=bad)])
        assert e.value.body["bad"] == [{"line": 2, "error": "source 不合法"}]

    env.w.upload([rec(ext_id=12), rec(ext_id="x" * 500), rec(ext_id="y" * 501)])
    assert env.w.upload([rec(ext_id="12")])["same"] == 1
    assert {r["ext_id"] for r in rows(env, "mac:example")} == {"12", "x" * 500, hashlib.sha256(b"y" * 501).hexdigest()}

    # the same id under another kind or source is another item
    assert env.w.upload([rec(kind="other", ext_id="12"), rec(source="mac:example-2", ext_id="12")])["new"] == 2

    # no id: identical items are one, an edited item is a second one, a deletion does not reach the original
    bare = {k: v for k, v in rec(source="mac:bare").items() if k != "ext_id"}
    got = env.w.upload([bare, bare, {**bare, "ext_id": None}, {**bare, "ext_id": ""}])
    assert (got["new"], got["same"]) == (1, 3)
    assert env.w.upload([{**bare, "payload": {"text": "edited"}}, {**bare, "gone": True}])["new"] == 2
    assert {p["text"] for p in current(env, "mac:bare").values()} == {"one", "edited"}

    # a reused id: the new item becomes a version of the old one
    env.w.upload([rec(source="mac:reused", ext_id="1"), rec(source="mac:reused", ext_id="1", t=1796814000000, payload={"text": "another item"})])
    assert len(rows(env, "mac:reused")) == 2 and current(env, "mac:reused") == {"1": {"text": "another item"}}


def test_time(env):
    def captured(ext_id: str) -> int:
        return ingest_ms(env.scalar("SELECT t_captured FROM records WHERE ext_id = %s ORDER BY t_captured DESC LIMIT 1", ext_id))

    def ingest_ms(t: datetime) -> int:
        return round(t.timestamp() * 1000)

    # t_captured_ms, then created_ms of the header, then the server's own time
    bare = {k: v for k, v in rec().items() if k != "t_captured_ms"}
    lines = [{"local_helper_batch": 1, "created_ms": 1796814000000}, {**bare, "ext_id": "own", "t_captured_ms": 1796810400000}, {**bare, "ext_id": "header"}]
    env.w.put_batch("\n".join(map(json.dumps, lines)).encode())
    began = int(time.time() * 1000)
    env.w.put_batch(json.dumps({**bare, "ext_id": "server"}).encode())
    assert captured("own") == 1796810400000 and captured("header") == 1796814000000 and began - 1000 <= captured("server") <= time.time() * 1000 + 1000

    # a deletion needs an event time too
    with pytest.raises(UploadError) as e:
        env.w.upload([{"source": "mac:example", "kind": "item", "ext_id": "own", "gone": True}])
    assert e.value.body["bad"] == [{"line": 2, "error": "缺少 t_event_ms"}]

    # an unknown time and an all-day item are said in the payload
    unknown = {"text": "undated", "time_from": "unknown"}
    whole_day = {"title": "Fair", "all_day": True, "start_day": "2026-12-25", "end_day": "2026-12-25"}
    env.w.upload([rec(ext_id="undated", t=0, payload=unknown), rec(ext_id="fair", payload=whole_day)])
    assert current(env, "mac:example")["undated"] == unknown and current(env, "mac:example")["fair"] == whole_day

    # equal capture times: the later arrival is current. A capture time in the future outranks a correction made now
    env.w.upload([rec(ext_id="tie", payload={"text": "first"})])
    env.w.upload([rec(ext_id="tie", payload={"text": "second"})])
    ahead = 1796810400000 + 365 * 24 * H
    env.w.upload([rec(ext_id="clock", payload={"text": "wrong clock"}, t_captured_ms=ahead)])
    env.w.upload([rec(ext_id="clock", payload={"text": "corrected"}, t_captured_ms=1796810400000)])
    assert current(env, "mac:example")["tie"] == {"text": "second"} and current(env, "mac:example")["clock"] == {"text": "wrong clock"}
    env.w.upload([rec(ext_id="clock", payload={"text": "corrected"}, t_captured_ms=ahead + 1)])
    assert current(env, "mac:example")["clock"] == {"text": "corrected"}


def test_bookmark(env):
    s = "mac:example"
    env.w.upload([rec()], cursors={s: {"one": {"at": 1}, "two": {"at": 1}}})
    batch = json.dumps({"local_helper_batch": 1, "created_ms": 1, "cursors": {s: {"one": {"at": 2}}}}).encode()

    # the whole value is replaced, by a batch without records too
    assert env.w.put_batch(batch)["records"] == 0
    assert bookmark(env, s) == {"one": {"at": 2}}

    # a refused batch changes nothing: no record, no bookmark
    with pytest.raises(UploadError):
        env.w.upload([rec(ext_id="b"), rec(ext_id="c", gone="yes")], cursors={s: {"one": {"at": 9}}})
    assert bookmark(env, s) == {"one": {"at": 2}} and len(rows(env, s)) == 1

    # the last writer wins, on whichever device; the same bytes again do not bring an old bookmark back
    with env.pool.connection() as conn, conn.transaction():
        other = Client(token=auth.create_token(conn, auth.create_device(conn, "another device", "server"), ["write"]), http=env.http)
    other.upload([], cursors={s: {"one": {"at": 3}}})
    received = entry(env, s)["last_received"]
    assert env.w.put_batch(batch)["status"] == "duplicate"
    assert bookmark(env, s) == {"one": {"at": 3}} and entry(env, s)["last_received"] == received

    # no `cursors`: unchanged. null: cleared
    env.w.upload([rec(ext_id="b")])
    assert bookmark(env, s) == {"one": {"at": 3}}
    env.w.upload([], cursors={s: None})
    assert entry(env, s)["cursor"] is None and entry(env, s)["record_count"] == 2


def test_what_a_write_token_can_do(env):
    env.w.upload([rec()], cursors={"mac:example": {"at": 1}})
    assert bookmark(env, "mac:example") == {"at": 1} and of_status(env, "mac:example")["record_count"] == 1
    for path in ("/v1/records", "/v1/records/1", "/v1/events", "/v1/search?q=one", f"/v1/blobs/sha256:{'0' * 64}"):
        assert env.http.get(path, headers=env.w.headers).status_code == 403, path

    # a token that may read may not deliver. What it reads is decided per source and device (tests/test_authorization.py)
    with pytest.raises(UploadError) as e:
        env.r.upload([rec(ext_id="b")])
    assert e.value.status == 403 and current(env, "mac:example") == {"a": {"text": "one"}}

    # what this Mac's own programs write is refused as a record
    assert (ingest.LOCAL_SOURCES, ingest.LOCAL_KINDS) == (("secretary", "mac:gateway", "local-helper"), ("gateway.turn", "push.sent", "ledger.erase"))
    own = [rec(source=s) for s in ingest.LOCAL_SOURCES] + [rec(kind=k) for k in (*ingest.LOCAL_KINDS, "chat.message")]
    for r in own:
        with pytest.raises(UploadError) as e:
            env.w.upload([r])
        assert e.value.status == 422 and [b["line"] for b in e.value.body["bad"]] == [2], r
    assert len(rows(env, "mac:example")) == 1

    # section 13: a bookmark for the same sources is accepted, because `*` is allowed here
    for s in ingest.LOCAL_SOURCES:
        env.w.upload([], cursors={s: {"at": 1}})
        assert bookmark(env, s) == {"at": 1}

    # section 13: another device reads the bookmark too, as long as the source may be delivered and is not closed to it
    with env.pool.connection() as conn, conn.transaction():
        other = Client(token=auth.create_token(conn, auth.create_device(conn, "another device", "server"), ["write"]), http=env.http)
    assert other.exchange(["mac:example"])["sources"]["mac:example"]["cursor"] == {"at": 1}

    # closed to every device: missing from the status, and its bookmark, count and times are withheld. The same if it may not be kept
    row = kept(env, "mac:example")
    decide(env, "mac:example", ACCESS, ANY, DENY)
    assert {s["source_id"] for s in env.w.status()["sources"]} == set(ingest.LOCAL_SOURCES)
    assert entry(env, "mac:example") is None and other.exchange(["mac:example"])["sources"]["mac:example"] is None
    decide(env, "mac:example", ACCESS, ANY, ALLOW)
    decide(env, "mac:example", RETAIN, HERE, DENY)
    assert entry(env, "mac:example") is None and kept(env, "mac:example") == row
    decide(env, "mac:example", RETAIN, HERE, ALLOW)
    assert bookmark(env, "mac:example") == {"at": 1} and entry(env, "mac:example")["record_count"] == 1


def test_backfill_keeps_the_live_position_and_the_current_version(env):
    s, live = "mac:example", {"live": {"at": 50}}
    env.w.upload([rec(t=2000, payload={"text": "now"})], cursors={s: live})
    assert env.w.upload([rec(t=1000, payload={"text": "before"}), rec(ext_id="old", t=500)])["new"] == 2
    assert bookmark(env, s) == live and current(env, s) == {"a": {"text": "now"}, "old": {"text": "one"}}
    env.w.upload([rec(ext_id="older", t=100)], cursors={s: {**live, "backfill": {"at": 7}}})
    assert bookmark(env, s) == {**live, "backfill": {"at": 7}}
    assert env.w.upload([rec(t=1000, payload={"text": "before"}), rec(ext_id="old", t=500), rec(ext_id="older", t=100)])["same"] == 3


# ───────────── failures ─────────────

def test_failure_table(env):
    """Each row of the table is provoked. Status and body are the ones on the page, and nothing is stored or moved."""
    table = {name: (status, body.strip("`")) for name, status, body in
             re.findall(r"^\| ([a-z-]+) \| (\w+) \| (.+?) \| ", PAGE.split("## 10.")[1].split("## 11.")[0], re.M)}
    http, settings, blobs = env.http, env.http.app.state.settings, env.ctx.blobs.root
    env.w.upload([rec(ext_id="first")], cursors={"mac:example": {"at": 1}, "mac:example-guarded": {"tasks": {"id": 1, "conditional": True}}})
    header = {"local_helper_batch": 1, "created_ms": 2, "cursors": {"mac:example": {"at": 2}}}

    def body(*lines: dict) -> bytes:
        return ("\n".join(json.dumps(x) for x in lines) + "\n").encode()

    good, photo = body(header, rec(ext_id="good")), b"a photo"
    sha = hashlib.sha256(photo).hexdigest()

    def put(raw: bytes, path: str | None = None, token: dict | None = None) -> httpx.Response:
        path = path or f"/v1/batches/sha256:{hashlib.sha256(raw).hexdigest()}"
        return http.put(path, content=raw, headers=env.w.headers if token is None else token)

    def put_file(source: str | None = "mac:example") -> httpx.Response:
        return put(photo, f"/v1/blobs/sha256:{sha}", {**env.w.headers, **({"Local-Helper-Source": source} if source else {})})

    def not_allowed() -> httpx.Response:
        """The token is the one that delivers everything else here. The file and the batch get the same answer."""
        decide(env, "mac:example", RETAIN, HERE, DENY)
        try:
            file, batch = put_file(), put(good)
        finally:
            decide(env, "mac:example", RETAIN, HERE, ALLOW)
        assert (file.status_code, file.json()) == (batch.status_code, batch.json())
        return batch

    def revoked() -> httpx.Response:
        with env.pool.connection() as conn:
            device = auth.create_device(conn, "retired device", "server")
            token = auth.create_token(conn, device, ["write"])
            auth.revoke_device(conn, device)
        return put(good, token={"Authorization": f"Bearer {token}"})

    def limited(name: str, limit: int, call) -> httpx.Response:
        before = getattr(settings, name)
        object.__setattr__(settings, name, limit)               # the settings are frozen; this instance belongs to this test
        try:
            return call()
        finally:
            object.__setattr__(settings, name, before)

    def library_gone() -> httpx.Response:
        away = blobs.with_name("archive-away")
        blobs.rename(away)
        try:
            return put(good)
        finally:
            shutil.rmtree(blobs, ignore_errors=True)
            away.rename(blobs)

    no_time = {k: v for k, v in rec(ext_id="bad").items() if k != "t_event_ms"}
    provoke = {
        "no-token": lambda: put(good, token={}),
        "revoked-token": revoked,
        "wrong-scope": lambda: put(good, token=env.r.headers),
        "not-authorized": not_allowed,
        "bookmark-changed": lambda: put(body({**header, "local_helper_batch": 2, "if_cursors": {"mac:example": "new"}}, rec(ext_id="good"))),
        "bookmark-protected": lambda: put(body({**header, "cursors": {**header["cursors"], "mac:example-guarded": {"tasks": {"id": 0}}}}, rec(ext_id="good"))),
        "missing-file": lambda: put(body(header, rec(ext_id="photo", blobs=[{"sha256": sha, "role": "original"}]))),
        "batch-too-large": lambda: limited("max_batch_bytes", 100, lambda: put(good)),
        "no-source": lambda: limited("max_blob_bytes", 3, lambda: put_file(None)),      # too large as well: the missing name comes first
        "file-too-large": lambda: limited("max_blob_bytes", 3, put_file),
        "bad-records": lambda: put(body(header, rec(ext_id="good"), no_time)),
        "bad-header": lambda: put(body({**header, "cursors": []}, rec(ext_id="good"))),
        "unreadable-batch": lambda: put(gzip.compress(good)[:-1]),
        "wrong-fingerprint": lambda: put(good, f"/v1/batches/sha256:{'0' * 64}"),
        "malformed-address": lambda: put(good, "/v1/batches/sha256:123"),
        "server-error": library_gone,
    }
    assert set(table) == {*provoke, "no-answer"} and table["no-answer"] == ("none", "none")
    held = lambda: (said(env, "mac:example"), bookmark(env, "mac:example"), env.scalar("SELECT count(*) FROM batches"), env.scalar("SELECT count(*) FROM blobs"))
    before = held()
    for name, call in provoke.items():
        r = call()
        text = re.sub(r"[0-9a-f]{64}", "<sha256>", json.dumps(r.json(), ensure_ascii=False, separators=(",", ":")))
        assert (str(r.status_code), text) == table[name], name
        assert held() == before, name

    # what the table tells the collector to do works: the file first, then the same bytes; after a 500 or an approval, the same bytes.
    # Only now does the bookmark move
    batch = body(header, rec(ext_id="photo", blobs=[{"sha256": sha, "role": "original"}]))
    assert put_file().status_code == 201 and bookmark(env, "mac:example") == {"at": 1}
    assert put(batch).status_code == 200 and put(good).json()["new"] == 1 and bookmark(env, "mac:example") == {"at": 2}

    # `bad` stops at 100 lines
    many = put(body(header, *[{**no_time, "ext_id": str(i)} for i in range(130)])).json()
    assert [b["line"] for b in many["bad"]] == list(range(2, 102))


# ───────────── erasure ─────────────

def test_erased_items_stay_erased(env):
    s, t0 = "mac:example", ms("2026-12-09T10:00:00")
    env.w.upload([rec(ext_id="in", t=t0), rec(ext_id="out", t=t0 + 2 * H)], cursors={s: {"at": 1}})
    hour = Scope(datetime(2026, 12, 9, 10, tzinfo=timezone.utc), datetime(2026, 12, 9, 11, tzinfo=timezone.utc), source=s)
    erase.execute(env.pool, env.ctx.blobs, hour, by="test", screenpipe=None)
    assert bookmark(env, s) == {"at": 1}                                    # an erasure does not touch the bookmark
    (row,) = [r for r in rows(env, s) if r["ext_id"] == "in"]
    assert row["payload"] == {} and row["erased_by"] and row["t_event"] == t0

    # again, late, and under a new id: accepted, refused, the bookmark moves. Section 13: two more ledger rows each time
    for n, late in enumerate((rec(ext_id="in", t=t0), rec(ext_id="late", t=t0 + 60_000), rec(ext_id="in-again", t=t0)), 2):
        size = env.scalar("SELECT count(*) FROM records")
        got = env.w.upload([late, rec(ext_id=f"other-{n}", t=t0 + 2 * H)], cursors={s: {"at": n}})
        assert (got["status"], got["new"], got["refused"]) == ("stored", 1, 1) and bookmark(env, s) == {"at": n}
        assert env.scalar("SELECT count(*) FROM records") == size + 1 + 2
    assert set(current(env, s)) == {"out", "other-2", "other-3", "other-4"}
    env.project()
    assert all(r["payload"] == {} for r in rows(env, s) if r["ext_id"] in ("in", "late", "in-again"))

    # the source moves the item out of the range: its new version is readable
    assert env.w.upload([rec(ext_id="in", t=t0 + 3 * H)])["new"] == 1 and "in" in current(env, s)

    # by identity: every later record of the errand, whatever its time
    errand = "2026-12-20-153012"
    step = lambda ext_id, t: rec(source="mac:errand", kind="errand.said", ext_id=ext_id, t=t, payload={"said": "book a table"})
    env.w.upload([step(f"{errand}/s1", t0)])
    erase.execute(env.pool, env.ctx.blobs, Scope(errand=errand), by="test", screenpipe=None)
    assert env.w.upload([step(f"{errand}/s1", t0), step(f"{errand}/s2", t0 + 90 * 24 * H)])["refused"] == 2
    assert env.w.upload([step("2026-12-20-153013/s1", t0)])["new"] == 1


# ───────────── the examples ─────────────

def tasks(path: Path, *new: tuple) -> Path:
    """The app's library. (id, done_ms, tz_offset_min, title)."""
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, done_ms, tz_offset_min INTEGER, title)")
    db.executemany("INSERT INTO tasks VALUES (?, ?, ?, ?)", new)
    db.commit()
    db.close()
    return path


def sql(path: Path, *statements: str) -> None:
    db = sqlite3.connect(path)
    for s in statements:
        db.execute(s)
    db.commit()
    db.close()


T = ms("2026-12-09T09:00:00")


def task(i: int, title: str = "", t: object = None) -> tuple:
    return i, T + i * 60_000 if t is None else t, 0, title or f"task {i}"


def test_ids_gaps_a_bad_row_and_a_purge(env, tmp_path, monkeypatch):
    monkeypatch.setattr(ids, "PAGE", 2)
    f, s = tmp_path / "tasks.sqlite", ids.SOURCE
    # rows 1-3 were purged before the first run: never within reach, not lost. 6 and 7 were never used. 8 has no usable time
    tasks(f, task(4), task(5), task(8, t="yesterday"), task(9), task(10, "a\x00b"))
    assert ids.sync(env.w, str(f), DAY) == {"new": 4, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
    assert {i: p["title"] for i, p in current(env, s).items()} == {"4": "task 4", "5": "task 5", "9": "task 9", "10": "ab"}
    assert bookmark(env, s)["tasks"]["id"] == 10 and of_status(env, s)["stuck"] == [f"tasks 8：缺少 t_event_ms (since {DAY})"]

    # nothing new: the bad row is tried again, keeps its first day, and nothing else is sent
    n = len(rows(env, s))
    assert ids.sync(env.w, str(f), "2026-12-10") == {"new": 0, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
    assert len(rows(env, s)) == n and DAY in bookmark(env, s)["tasks"]["stuck"]["8"]

    # the app repairs the row: delivered, no longer stuck
    sql(f, f"UPDATE tasks SET done_ms = {T + 8 * 60_000} WHERE id = 8")
    assert ids.sync(env.w, str(f), DAY) == {"new": 1, "same": 0, "refused": 0, "stuck": 0, "lost": 0}

    # rows are added and purged between two runs: 11 to 14 can no longer be read, and that is counted
    tasks(f, *(task(i) for i in range(11, 18)))
    sql(f, "DELETE FROM tasks WHERE id < 15")
    assert ids.sync(env.w, str(f), DAY) == {"new": 3, "same": 0, "refused": 0, "stuck": 0, "lost": 4}
    assert of_status(env, s)["lost"] == [f"tasks 丢了 4 个，最后一个是第 14 个（{DAY}）：purged by the app before they were read"]
    assert not any(r["gone"] for r in rows(env, s)) and "4" in current(env, s)              # a purge is not a deletion

    # a bad row that is purged before it could be delivered is lost; an emptied table is an empty scan
    tasks(f, task(18, t="tomorrow"))
    assert ids.sync(env.w, str(f), DAY)["stuck"] == 1
    sql(f, "DELETE FROM tasks")
    assert ids.sync(env.w, str(f), DAY) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 5}
    assert ids.sync(env.w, str(f), DAY)["lost"] == 5


def test_ids_too_large_is_set_aside(env, tmp_path):
    f = tasks(tmp_path / "tasks.sqlite", task(1), task(2, "x" * 600_000), task(3))
    assert ids.sync(env.w, str(f), DAY) == {"new": 2, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
    assert of_status(env, ids.SOURCE)["stuck"] == [f"tasks 2：payload over 512 KiB (since {DAY})"]


@pytest.mark.parametrize("again", [
    [task(1, "new 1")],                                                     # fewer ids were issued than were read
    [task(i, f"new {i}", T + 90 * 24 * H + i) for i in range(1, 6)],        # as many, and row 3 holds another time
], ids=["fewer", "another time"])
def test_ids_started_again_stops(env, tmp_path, again):
    f = tasks(tmp_path / "tasks.sqlite", task(1), task(2), task(3))
    ids.sync(env.w, str(f), DAY)
    before, at = said(env, ids.SOURCE), bookmark(env, ids.SOURCE)["tasks"]
    f.unlink()
    tasks(f, *again)
    for day in (DAY, "2026-12-10"):                                         # it stays stopped, and says since when
        with pytest.raises(SystemExit, match="started again"):
            ids.sync(env.w, str(f), day)
        now = bookmark(env, ids.SOURCE)["tasks"]
        assert now.pop("down")["day"] == DAY and now == at and said(env, ids.SOURCE) == before


def test_ids_a_library_that_looks_the_same(env, tmp_path):
    """Section 13: a new library whose ids run past the bookmark, without the row at the bookmark, is taken for the old one."""
    f = tasks(tmp_path / "tasks.sqlite", task(1), task(2), task(3))
    ids.sync(env.w, str(f), DAY)
    f.unlink()
    tasks(f, *(task(i, f"new {i}") for i in (1, 2, 4)))
    assert ids.sync(env.w, str(f), DAY)["new"] == 1
    assert {i: p["title"] for i, p in current(env, ids.SOURCE).items()} == {"1": "task 1", "2": "task 2", "3": "task 3", "4": "new 4"}


def test_ids_unreadable_library(env, tmp_path):
    f = tasks(tmp_path / "tasks.sqlite", task(1))
    ids.sync(env.w, str(f), DAY)
    at = bookmark(env, ids.SOURCE)
    lock = sqlite3.connect(f, isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    with pytest.raises(SystemExit, match="locked"):
        ids.sync(env.w, str(f), DAY)
    lock.close()
    assert bookmark(env, ids.SOURCE)["tasks"] == {**at["tasks"], "down": {"day": DAY, "why": "cannot read the library: database is locked"}}
    assert ids.sync(env.w, str(f), DAY)["new"] == 0 and bookmark(env, ids.SOURCE) == at     # readable again: no longer reported


def visit(i: str, at: str, updated: str | None = None, **over) -> dict:
    return {"id": i, "at": at, "updated_at": updated or at, "title": f"visit {i}", "minutes": 30, **over}


def answer(path: Path, *visits: dict) -> str:
    path.write_text(json.dumps(visits))
    return str(path)


def test_window_overlap_edits_and_late_items(env, tmp_path):
    f, s, now = tmp_path / "visits.json", window.SOURCE, ms("2026-12-09T12:00:00")
    # nothing yet, then two visits in the same second
    assert window.sync(env.w, answer(f), now, DAY)["new"] == 0 and rows(env, s) == [] and "newest_ms" not in bookmark(env, s)["visits"]
    a, b = visit("a", "2026-12-09T10:00:00+00:00"), visit("b", "2026-12-09T10:00:00+00:00")
    assert window.sync(env.w, answer(f, a), now, DAY)["new"] == 1

    # the second one was synced later, on the very second of the bookmark. The overlap itself adds nothing
    assert window.sync(env.w, answer(f, a, b), now, DAY) == {"new": 1, "same": 1, "refused": 0, "stuck": 0, "lost": 0}
    assert window.sync(env.w, answer(f, a, b), now, DAY) == {"new": 0, "same": 2, "refused": 0, "stuck": 0, "lost": 0}
    assert len(rows(env, s)) == 2 and bookmark(env, s)["visits"]["newest_ms"] == ms("2026-12-09T10:00:00")

    # an edit and a deletion inside the overlap: new versions
    a2 = visit("a", a["at"], "2026-12-09T10:30:00+00:00", minutes=45)
    b2 = visit("b", b["at"], "2026-12-09T10:31:00+00:00", deleted=True)
    assert window.sync(env.w, answer(f, a2, b2), now, DAY)["new"] == 2
    assert {i: p["minutes"] for i, p in current(env, s).items()} == {"a": 45}

    # a visit that has left the answer proves nothing: no deletion
    assert window.sync(env.w, answer(f), now, DAY)["new"] == 0 and set(current(env, s)) == {"a"}

    # a visit dated after the end of the window waits, and does not pull the bookmark with it
    c = visit("c", "2026-12-09T15:00:00+00:00", "2026-12-09T11:00:00+00:00")
    assert window.sync(env.w, answer(f, a2, c), now, DAY)["new"] == 0
    assert window.sync(env.w, answer(f, a2, c), now + 4 * H, DAY)["new"] == 1


def test_window_backfill(env, tmp_path):
    """A visit synced after the overlap has passed is out of reach for the live run, and `--since` finds it."""
    f, s, now = tmp_path / "visits.json", window.SOURCE, ms("2026-12-09T12:00:00")
    a, late = visit("a", "2026-12-09T10:00:00+00:00"), visit("late", "2026-12-01T10:00:00+00:00")
    window.sync(env.w, answer(f, a), now, DAY)
    at = bookmark(env, s)
    assert window.sync(env.w, answer(f, a, late), now, DAY)["new"] == 0
    assert window.sync(env.w, answer(f, a, late), now, DAY, ms("2026-12-01T00:00:00")) == {"new": 1, "same": 1, "refused": 0, "stuck": 0, "lost": 0}
    assert bookmark(env, s) == at and set(current(env, s)) == {"a", "late"}

    # `--since` later than the bookmark would skip what lies between: it reads from the bookmark instead
    b, c = visit("b", "2026-12-09T13:00:00+00:00"), visit("c", "2026-12-11T10:00:00+00:00")
    assert window.sync(env.w, answer(f, a, b, c), now + 72 * H, DAY, ms("2026-12-11T00:00:00"))["new"] == 2


def test_window_offsets_and_the_repeated_hour(env, tmp_path):
    """London, 25 October 2026: 01:30 comes twice. Tokyo at the same instant as the first."""
    f, now = tmp_path / "visits.json", ms("2026-10-26T00:00:00")
    window.sync(env.w, answer(f, visit("first", "2026-10-25T01:30:00+01:00"), visit("second", "2026-10-25T01:30:00+00:00"),
                              visit("tokyo", "2026-10-25T09:30:00+09:00")), now, DAY)
    got = {r["ext_id"]: (r["t_event"], r["tz_offset_min"]) for r in rows(env, window.SOURCE)}
    assert got == {"first": (ms("2026-10-25T00:30:00"), 60), "second": (ms("2026-10-25T01:30:00"), 0), "tokyo": (ms("2026-10-25T00:30:00"), 540)}


def test_window_a_bad_item_and_a_bad_answer(env, tmp_path):
    f, s, now = tmp_path / "visits.json", window.SOURCE, ms("2026-12-09T12:00:00")
    good, bad = visit("good", "2026-12-09T10:00:00+00:00"), visit("bad", "2026-12-09T01:00:00+00:00")
    del bad["title"]
    assert window.sync(env.w, answer(f, bad, good), now, DAY) == {"new": 1, "same": 0, "refused": 0, "stuck": 1, "lost": 0}
    at = bookmark(env, s)

    # half an answer, an error message instead of a list, no answer: unreadable
    for text in ('[{"id": "x", "at"', '{"error": "rate limited"}', None):
        f.write_text(text) if text else f.unlink()
        with pytest.raises(SystemExit, match="cannot read the visits"):
            window.sync(env.w, str(f), now, DAY)
        assert {k: v for k, v in bookmark(env, s)["visits"].items() if k != "down"} == at["visits"]

    # the bad item is asked for by its id although it lies outside the overlap; once it can be read it is delivered
    assert window.sync(env.w, answer(f, visit("bad", bad["at"]), good), now, DAY) == {"new": 1, "same": 1, "refused": 0, "stuck": 0, "lost": 0}
    assert "down" not in bookmark(env, s)["visits"]

    # a bad item is repaired and moved to a later time than the window: the bookmark stays inside the window
    window.sync(env.w, answer(f, good, {**bad, "id": "moved", "at": "2026-12-09T10:05:00+00:00"}), now, DAY)
    moved, d = visit("moved", "2026-12-09T20:00:00+00:00", "2026-12-09T11:00:00+00:00"), visit("d", "2026-12-09T13:30:00+00:00")
    assert window.sync(env.w, answer(f, good, moved), now, DAY)["stuck"] == 0 and bookmark(env, s)["visits"]["newest_ms"] == now
    assert window.sync(env.w, answer(f, good, moved, d), now + 2 * H, DAY)["new"] == 1

    # refused, then removed at the source before it was ever delivered: lost
    window.sync(env.w, answer(f, visit("large", "2026-12-09T13:40:00+00:00", title="x" * 600_000)), now + 2 * H, DAY)
    assert window.sync(env.w, answer(f), now + 2 * H, DAY) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 1}


def atomically(f: Path, data: bytes) -> None:
    """As programs save a file: written next to it, then moved over it."""
    new = f.with_name("new")
    new.write_bytes(data)
    os.replace(new, f)


def card_bytes(name: str, updated: str = "2026-12-09T09:00:00+00:00") -> bytes:
    return json.dumps({"name": name, "phone": "555-0100", "updated_at": updated}).encode()


def card(folder: Path, i: str, name: str = "", updated: str = "2026-12-09T09:00:00+00:00", mtime: int | None = None) -> Path:
    p = folder / f"{i}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(card_bytes(name or f"card {i}", updated))
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


ALFA, BETA = card_bytes("ALFA"), card_bytes("BETA", "2026-12-09T10:00:00+00:00")
BROKEN = ALFA[:-1] + b"]"


def quietly(f: Path, data: bytes, write=Path.write_bytes) -> None:
    """Other content, while size and modification time stay as they were."""
    st = f.stat()
    assert data != f.read_bytes()
    write(f, data)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert (f.stat().st_size, f.stat().st_mtime_ns) == (st.st_size, st.st_mtime_ns)


def test_snapshot_add_change_delete_return(env, tmp_path):
    d, s = tmp_path / "cards", cards.SOURCE
    now = iter(range(ms("2026-12-09T12:00:00"), ms("2026-12-10T12:00:00"), H))
    run = lambda: cards.sync(env.w, str(d), next(now), DAY)
    first = card(d, "c-1", mtime=1_000_000)
    card(d, "family/c-2")
    keep = first.read_bytes()
    assert run()["new"] == 2 and set(current(env, s)) == {"c-1", "family/c-2"}
    assert run() == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 0}

    card(d, "c-1", "renamed", "2026-12-09T10:00:00+00:00")
    assert run()["new"] == 1 and current(env, s)["c-1"]["name"] == "renamed"
    first.unlink()
    assert run()["new"] == 1 and set(current(env, s)) == {"family/c-2"}
    assert run()["new"] == 0                                                # a deletion is said once

    # it returns from a backup, with its old content and its old file time: the scan time makes it current
    first.write_bytes(keep)
    os.utime(first, (1_000_000, 1_000_000))
    assert run()["new"] == 1 and current(env, s)["c-1"]["name"] == "card c-1"
    assert [r["gone"] for r in rows(env, s) if r["ext_id"] == "c-1"] == [False, False, True, False]

    # the clock is set back a day: a change made now still comes after the last scan
    card(d, "c-1", "after the clock change")
    cards.sync(env.w, str(d), ms("2026-12-08T12:00:00"), DAY)
    assert current(env, s)["c-1"]["name"] == "after the clock change"

    # complete and empty: everything was deleted
    shutil.rmtree(d / "family")
    first.unlink()
    assert run()["new"] == 2 and current(env, s) == {} and bookmark(env, s)["cards"]["cards"] == {}


def test_snapshot_failed_scan_is_not_a_deletion(env, tmp_path):
    d, s, now = tmp_path / "cards", cards.SOURCE, ms("2026-12-09T12:00:00")
    card(d, "c-1")
    card(d, "family/c-2")
    cards.sync(env.w, str(d), now, DAY)
    before, at = said(env, s), bookmark(env, s)["cards"]

    def fails(why: str) -> None:
        with pytest.raises(SystemExit, match=why):
            cards.sync(env.w, str(d), now + H, DAY)
        after = bookmark(env, s)["cards"]
        assert why in after.pop("down")["why"] and after == at and said(env, s) == before

    # one subfolder cannot be listed: the listing is partial
    (d / "family").chmod(0)
    try:
        assert os.listdir(d) and [p.name for p in d.rglob("*.json")] == ["c-1.json"]       # what a careless scan would see
        fails("PermissionError")
    finally:
        (d / "family").chmod(0o755)

    # not mounted: the folder is missing, or an empty one stands in its place
    away = d.rename(tmp_path / "away")
    fails("FileNotFoundError")
    d.mkdir()
    fails("not the folder read before")
    d.rmdir()
    away.rename(d)
    assert cards.sync(env.w, str(d), now + 2 * H, DAY) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert "down" not in bookmark(env, s)["cards"]

    # one card cannot be read, one is half written: both exist, neither is deleted, the others go on
    (d / "c-1.json").chmod(0)
    (d / "family/c-2.json").write_text('{"name": "ca')
    card(d, "c-3")
    try:
        assert cards.sync(env.w, str(d), now + 3 * H, DAY) == {"new": 1, "same": 0, "refused": 0, "stuck": 2, "lost": 0}
        os.utime(d / "c-1.json", (5, 5))                                    # its time says nothing about its content, before or after
        assert cards.sync(env.w, str(d), now + 4 * H, DAY)["stuck"] == 2
    finally:
        (d / "c-1.json").chmod(0o644)
    assert set(current(env, s)) == {"c-1", "family/c-2", "c-3"} and not any(r["gone"] for r in rows(env, s))
    card(d, "family/c-2", "finished")                                       # and c-1, read again, is what the ledger holds: not sent
    assert cards.sync(env.w, str(d), now + 5 * H, DAY) == {"new": 1, "same": 0, "refused": 0, "stuck": 0, "lost": 0}

    # a new card that was never readable and is then removed: lost, and no deletion for something never delivered
    (d / "c-4.json").write_text("{")
    cards.sync(env.w, str(d), now + 6 * H, DAY)
    (d / "c-4.json").unlink()
    assert cards.sync(env.w, str(d), now + 7 * H, DAY)["lost"] == 1 and "c-4" not in {r["ext_id"] for r in rows(env, s)}

    # the folder was replaced on purpose, and the user says so
    shutil.copytree(d, tmp_path / "copy")
    d.rename(tmp_path / "old")
    (tmp_path / "copy").rename(d)
    (d / "c-3.json").unlink()
    with pytest.raises(SystemExit):
        cards.sync(env.w, str(d), now + 8 * H, DAY)
    assert cards.sync(env.w, str(d), now + 9 * H, DAY, replaced=True)["new"] == 1 and set(current(env, s)) == {"c-1", "family/c-2"}


def test_snapshot_interrupted_before_a_repaired_card(env, tmp_path, monkeypatch):
    """A card that could not be read stays in `stuck` until the batch that delivers it, so a run cut short before that batch
    does not forget it: if the card is removed next, it is counted as lost."""
    monkeypatch.setattr(cards, "PAGE", 1)
    d, s, now = tmp_path / "cards", cards.SOURCE, ms("2026-12-09T12:00:00")
    d.mkdir()
    (d / "c-9.json").write_text("{")
    assert cards.sync(env.w, str(d), now, DAY)["stuck"] == 1
    card(d, "c-1")
    card(d, "c-9")
    with pytest.raises(Killed):
        cards.sync(Dying(env.w, 2, False), str(d), now + H, DAY)
    assert set(current(env, s)) == {"c-1"} and set(bookmark(env, s)["cards"]["stuck"]) == {"c-9"}
    (d / "c-9.json").unlink()
    assert cards.sync(env.w, str(d), now + 2 * H, DAY) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 1}


NOTHING = {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 0}


@pytest.mark.parametrize("write", [atomically, Path.write_bytes], ids=["replaced", "rewritten in place"])
def test_snapshot_a_change_that_keeps_size_and_time(env, tmp_path, write):
    """Size and modification time are no proof: a changed card is sent, a broken one is named and keeps its last version, and
    a repaired one is found."""
    d, s = tmp_path / "cards", cards.SOURCE
    now = iter(range(ms("2026-12-09T12:00:00"), ms("2026-12-10T12:00:00"), H))
    run = lambda day=DAY: cards.sync(env.w, str(d), next(now), day)
    f = card(d, "c-1", "ALFA", mtime=1_000_000)
    card(d, "c-2")
    assert run() == {**NOTHING, "new": 2} and run() == NOTHING

    quietly(f, BETA, write)
    assert run() == {**NOTHING, "new": 1} and run() == NOTHING
    assert [(r["payload"]["name"], r["t_event"]) for r in rows(env, s) if r["ext_id"] == "c-1"] == [("ALFA", T), ("BETA", T + H)]
    assert {i: p["name"] for i, p in current(env, s).items()} == {"c-1": "BETA", "c-2": "card c-2"}

    # broken: named since the first day, on every run; not deleted
    before = said(env, s)
    quietly(f, BROKEN, write)
    for day in (DAY, "2026-12-10"):
        assert run(day) == {**NOTHING, "stuck": 1} and said(env, s) == before
        assert of_status(env, s)["stuck"] == [f"cards c-1：JSONDecodeError (since {DAY})"]

    # repaired: what the ledger already holds is not sent, anything else is one more version
    quietly(f, BETA, write)
    assert run() == NOTHING and said(env, s) == before and of_status(env, s)["stuck"] == []
    quietly(f, BROKEN, write)
    assert run() == {**NOTHING, "stuck": 1}
    quietly(f, ALFA, write)
    assert run() == {**NOTHING, "new": 1} and current(env, s)["c-1"]["name"] == "ALFA"

    # broken, then removed: the ledger had it, so this is a deletion and not a loss
    quietly(f, BROKEN, write)
    assert run() == {**NOTHING, "stuck": 1}
    f.unlink()
    assert run() == {**NOTHING, "new": 1} and set(current(env, s)) == {"c-2"} and rows(env, s)[-2]["gone"]


def test_snapshot_a_locked_card_may_have_changed(env, tmp_path):
    """One card is edited and locked, the other only locked. Size and times do not tell which is which, so both are named, and
    the edit is found when they can be read."""
    d, s, now = tmp_path / "cards", cards.SOURCE, ms("2026-12-09T12:00:00")
    edited, kept = card(d, "c-1", "ALFA", mtime=1_000_000), card(d, "c-2", mtime=1_000_000)
    cards.sync(env.w, str(d), now, DAY)
    before = said(env, s)
    quietly(edited, BETA)
    edited.chmod(0)
    kept.chmod(0)
    try:
        for n, day in ((1, DAY), (2, "2026-12-10")):
            assert cards.sync(env.w, str(d), now + n * H, day) == {**NOTHING, "stuck": 2} and said(env, s) == before
            assert bookmark(env, s)["cards"]["stuck"] == dict.fromkeys(("c-1", "c-2"), f"PermissionError (since {DAY})")
    finally:
        edited.chmod(0o644)
        kept.chmod(0o644)
    assert cards.sync(env.w, str(d), now + 3 * H, DAY) == {**NOTHING, "new": 1}
    assert {i: p["name"] for i, p in current(env, s).items()} == {"c-1": "BETA", "c-2": "card c-2"}


def test_snapshot_a_file_without_an_identity_stops_the_run(env, tmp_path):
    """A file named only `.json` leaves an empty id, and the server would make up another one for each content. Nothing is sent and
    nothing is deleted until the listing is valid; then every change made in between is found."""
    d, s, now = tmp_path / "cards", cards.SOURCE, ms("2026-12-09T12:00:00")
    card(d, "c-1", "ALFA")
    removed = card(d, "c-2")
    cards.sync(env.w, str(d), now, DAY)
    before, at = said(env, s), bookmark(env, s)["cards"]
    removed.unlink()
    card(d, "c-1", "BETA")
    why = "a file is named only .json, so its card has no identity"
    for n, (name, day) in enumerate((("first", DAY), ("edited", "2026-12-10")), 1):
        nameless = card(d, "", name)
        assert nameless.name == ".json"
        with pytest.raises(SystemExit) as e:
            cards.sync(env.w, str(d), now + n * H, day)
        assert str(e.value) == f"cards: {why}" and said(env, s) == before
        assert bookmark(env, s)["cards"] == {**at, "down": {"day": DAY, "why": why}}

    nameless.rename(d / "c-3.json")
    assert cards.sync(env.w, str(d), now + 3 * H, DAY) == {**NOTHING, "new": 3}             # c-1 changed, c-2 is gone, c-3 is new
    assert {i: p["name"] for i, p in current(env, s).items()} == {"c-1": "BETA", "c-3": "edited"}
    assert {r["ext_id"] for r in rows(env, s)} == {"c-1", "c-2", "c-3"} and "down" not in bookmark(env, s)["cards"]

    # a bookmark written before this check may still list the empty id: it is dropped, and no deletion is sent for it
    held, at = said(env, s), bookmark(env, s)["cards"]
    env.w.upload([], cursors={s: {"cards": {**at, "cards": {**at["cards"], "": ["0", T]}}}})
    assert cards.sync(env.w, str(d), now + 4 * H, DAY) == NOTHING and said(env, s) == held
    assert bookmark(env, s)["cards"]["cards"] == at["cards"]


def test_snapshot_sends_only_other_content(env, tmp_path, monkeypatch):
    """Every card is read, but a new file time or a copy with the same content is no change."""
    d, sent, now = tmp_path / "cards", [], ms("2026-12-09T12:00:00")
    real = env.w.upload
    monkeypatch.setattr(env.w, "upload", lambda records, **more: sent.append([r["ext_id"] for r in records]) or real(records, **more))
    a, b, c = (card(d, f"c-{i}", "ALFA", mtime=1_000_000) for i in (1, 2, 3))
    cards.sync(env.w, str(d), now, DAY)
    assert cards.sync(env.w, str(d), now + H, DAY) == NOTHING
    os.utime(a, (5, 5))
    atomically(b, ALFA)
    assert cards.sync(env.w, str(d), now + 2 * H, DAY) == NOTHING
    quietly(c, BETA)
    assert cards.sync(env.w, str(d), now + 3 * H, DAY) == {**NOTHING, "new": 1}
    assert sent == [["c-1", "c-2", "c-3"], [], [], ["c-3"]]


@pytest.mark.parametrize("accepted", [False, True], ids=["before the second batch", "after it"])
def test_snapshot_interrupted_between_changed_cards(env, tmp_path, monkeypatch, accepted):
    """A fingerprint moves with the batch that delivers its card, so the next run finds the change that was not delivered."""
    monkeypatch.setattr(cards, "PAGE", 1)
    d, s, now = tmp_path / "cards", cards.SOURCE, ms("2026-12-09T12:00:00")
    files = [card(d, i, "ALFA", mtime=1_000_000) for i in ("c-1", "c-2")]
    cards.sync(env.w, str(d), now, DAY)
    first = bookmark(env, s)["cards"]["cards"]
    for f in files:
        quietly(f, BETA)
    with pytest.raises(Killed):
        cards.sync(Dying(env.w, 2, accepted), str(d), now + H, DAY)
    assert {i: p["name"] for i, p in current(env, s).items()} == {"c-1": "BETA", "c-2": "BETA" if accepted else "ALFA"}
    at = bookmark(env, s)["cards"]["cards"]
    assert at["c-1"] != first["c-1"] and (at["c-2"] != first["c-2"]) == accepted
    assert cards.sync(env.w, str(d), now + 2 * H, DAY) == {**NOTHING, "new": 0 if accepted else 1}
    assert {p["name"] for p in current(env, s).values()} == {"BETA"} and len(rows(env, s)) == 4


def test_snapshot_the_fingerprint_needs_the_token(env, tmp_path):
    """The bookmark outlives an erasure: it holds no content, nothing a guess could be tested with, and no sign that two cards are
    equal. A new token costs one more delivery and stores nothing twice."""
    d, s, now = tmp_path / "cards", cards.SOURCE, ms("2026-12-09T12:00:00")
    card(d, "c-1", "ALFA")
    card(d, "c-2", "ALFA")
    cards.sync(env.w, str(d), now, DAY)
    at, key = bookmark(env, s)["cards"]["cards"], env.w.headers["Authorization"].encode()
    assert at == {i: [hmac.new(key, i.encode() + b"\0" + ALFA, "sha256").hexdigest(), T] for i in ("c-1", "c-2")}
    assert at["c-1"][0] != at["c-2"][0]
    text = json.dumps(bookmark(env, s))
    for guess in (b"ALFA", b"555-0100", ALFA, b"c-1\0" + ALFA):
        assert guess.decode() not in text and hashlib.sha256(guess).hexdigest() not in text

    with env.pool.connection() as conn, conn.transaction():
        again = Client(token=auth.create_token(conn, auth.create_device(conn, "paired again", "test"), ["write"]), http=env.w.http)
    assert cards.sync(again, str(d), now + H, DAY) == {**NOTHING, "same": 2} and len(rows(env, s)) == 2
    assert all(bookmark(env, s)["cards"]["cards"][i][0] != at[i][0] for i in at)
    assert cards.sync(again, str(d), now + 2 * H, DAY) == NOTHING


def message(i: int, text: str = "", at: str = "") -> bytes:
    return json.dumps({"id": f"m-{i}", "at": at or f"2026-12-09T10:{i:02}:00+01:00", "role": "user", "text": text or f"message {i}"}).encode() + b"\n"


def test_append_half_a_line_and_a_line_that_cannot_be_read(env, tmp_path):
    f, s = tmp_path / "a.jsonl", log.SOURCE
    run = lambda: log.sync(env.w, str(f), DAY)
    f.write_bytes(message(1) + message(2)[:20])
    assert run()["new"] == 1 and bookmark(env, s)["a.jsonl"]["offset"] == len(message(1))
    f.write_bytes(message(1) + message(2) + b"{broken}\n" + b"\n" + message(3, at="not a time") + message(4))
    assert run() == {"new": 2, "same": 0, "refused": 0, "stuck": 2, "lost": 0}
    assert set(current(env, s)) == {"m-1", "m-2", "m-4"} and bookmark(env, s)["a.jsonl"]["offset"] == f.stat().st_size
    broken = len(message(1) + message(2))
    assert of_status(env, s)["stuck"] == [f"a.jsonl byte {broken}：JSONDecodeError (since {DAY})",
                                          f"a.jsonl byte {broken + len(b'{broken}' * 1) + 2}：ValueError (since {DAY})"]
    assert run() == {"new": 0, "same": 0, "refused": 0, "stuck": 2, "lost": 0}

    # a later line with the same id is an edit
    with open(f, "ab") as out:
        out.write(message(2, "edited", "2026-12-09T11:00:00+01:00"))
    assert run()["new"] == 1 and current(env, s)["m-2"]["text"] == "edited" and len([r for r in rows(env, s) if r["ext_id"] == "m-2"]) == 2


def test_append_rotation_truncation_and_replacement(env, tmp_path):
    f, s = tmp_path / "a.jsonl", log.SOURCE
    run = lambda: log.sync(env.w, str(f), DAY)
    f.write_bytes(message(1) + message(2))
    run()

    # rotated with lines that were not read yet, the last one without a line break: they come first, then the new file
    with open(f, "ab") as out:
        out.write(message(3) + message(4).rstrip(b"\n"))
    f.rename(tmp_path / "a.jsonl.1")
    f.write_bytes(message(5))
    assert run() == {"new": 3, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert set(current(env, s)) == {f"m-{i}" for i in range(1, 6)} and not any(r["gone"] for r in rows(env, s))

    # rewritten with the same messages at other offsets: the ids hold them together
    f.write_bytes(message(0) + message(5) + message(6))
    assert run() == {"new": 2, "same": 1, "refused": 0, "stuck": 0, "lost": 0}

    # cut to nothing, then a longer file with other messages: read from the start, and the unknown rest is reported
    f.write_bytes(b"")
    assert run()["lost"] == 1 and bookmark(env, s)["a.jsonl"]["offset"] == 0
    f.write_bytes(message(7) + b"{broken}\n")
    assert run() == {"new": 1, "same": 0, "refused": 0, "stuck": 1, "lost": 1}
    f.write_bytes(b"".join(message(i) for i in range(10, 20)))
    assert run() == {"new": 10, "same": 0, "refused": 0, "stuck": 0, "lost": 3}         # the unknown rest and the broken line

    # the end is cut off behind the last readable line, and a shorter line follows: it is not skipped
    whole = f.read_bytes()
    f.write_bytes(whole + b"x" * 500 + b"\n")
    assert run()["stuck"] == 1
    f.write_bytes(whole + message(20))
    assert run() == {"new": 1, "same": 10, "refused": 0, "stuck": 0, "lost": 4}
    assert not any(r["gone"] for r in rows(env, s))


X, Y, Q = message(1), message(2), message(3)
EDITED_X, EDITED_Y = message(1, "MESSAGE 1", "2026-12-09T11:00:00+01:00"), message(2, "MESSAGE 2", "2026-12-09T11:00:00+01:00")


@pytest.mark.parametrize("write", [atomically, Path.write_bytes], ids=["replaced", "rewritten in place"])
@pytest.mark.parametrize("data, new, same", [
    (message(0) + Y + Q, {"m-0": "message 0", "m-3": "message 3"}, 1),                     # another line before the last one read
    (message(0) + Y, {"m-0": "message 0"}, 1),                                             # the same without growing
    (X + EDITED_Y + Q, {"m-2": "MESSAGE 2", "m-3": "message 3"}, 1),                       # a newer version of the last one read, same place, same id
    (X + EDITED_Y, {"m-2": "MESSAGE 2"}, 1),
    (EDITED_X + Y + Q, {"m-1": "MESSAGE 1", "m-3": "message 3"}, 1),                       # a newer version of an earlier one
    (X + message(2, "message !") + Q, {"m-2": "message !", "m-3": "message 3"}, 1),        # other text, although `at` says the version is the same
], ids=["other line before", "other line, same size", "newer last line", "newer last line, same size", "newer earlier line", "same time, other text"])
def test_append_a_changed_file_is_read_again_although_the_last_line_is_where_it_was(env, tmp_path, write, data, new, same):
    f, s = tmp_path / "a.jsonl", log.SOURCE
    assert len({len(line) for line in (X, Y, EDITED_X, EDITED_Y, message(0))}) == 1        # the last line stays at the same byte
    f.write_bytes(X + Y)
    log.sync(env.w, str(f), DAY)
    before = rows(env, s)
    write(f, data)
    assert log.sync(env.w, str(f), DAY) == {"new": len(new), "same": same, "refused": 0, "stuck": 0, "lost": 0}
    now = current(env, s)
    assert {i: now[i]["text"] for i in new} == new and {"m-1", "m-2"} <= set(now)          # a line that left the file was not deleted
    assert [r for r in rows(env, s) if r["seq"] <= before[-1]["seq"]] == before and len(rows(env, s)) == 2 + len(new)
    assert log.sync(env.w, str(f), DAY) == {"new": 0, "same": 0, "refused": 0, "stuck": 0, "lost": 0}


def test_append_sends_only_the_added_lines(env, tmp_path, monkeypatch):
    f, s, sent = tmp_path / "a.jsonl", log.SOURCE, []
    real = env.w.upload
    monkeypatch.setattr(env.w, "upload", lambda records, **more: sent.append([r["ext_id"] for r in records]) or real(records, **more))
    f.write_bytes(X + Y)
    log.sync(env.w, str(f), DAY)
    for i in (3, 4):
        with open(f, "ab") as out:
            out.write(message(i))
        assert log.sync(env.w, str(f), DAY) == {"new": 1, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert log.sync(env.w, str(f), DAY)["new"] == 0
    assert sent == [["m-1", "m-2"], ["m-3"], ["m-4"], []] and [r["ext_id"] for r in rows(env, s)] == ["m-1", "m-2", "m-3", "m-4"]


def test_append_replaced_during_a_run(env, tmp_path, monkeypatch):
    """The run finishes the file it has open. The next run sees that the file is another one."""
    monkeypatch.setattr(log, "PAGE", 2)
    f, s, real = tmp_path / "a.jsonl", log.SOURCE, env.w.upload
    f.write_bytes(X + Y + Q)

    def upload(records, **more):
        monkeypatch.setattr(env.w, "upload", real)
        atomically(f, message(0) + Y + Q + message(4))
        return real(records, **more)
    monkeypatch.setattr(env.w, "upload", upload)
    assert log.sync(env.w, str(f), DAY)["new"] == 3 and set(current(env, s)) == {"m-1", "m-2", "m-3"}
    assert log.sync(env.w, str(f), DAY) == {"new": 2, "same": 2, "refused": 0, "stuck": 0, "lost": 0}
    assert set(current(env, s)) == {f"m-{i}" for i in range(5)} and len(rows(env, s)) == 5


def test_append_rotated_by_copying(env, tmp_path):
    """The file is copied to `.1` and emptied in place, so it is still the same file for the operating system."""
    f, s = tmp_path / "a.jsonl", log.SOURCE
    f.write_bytes(X + Y)
    log.sync(env.w, str(f), DAY)
    shutil.copy(f, tmp_path / "a.jsonl.1")
    with open(tmp_path / "a.jsonl.1", "ab") as out:
        out.write(Q)
    f.write_bytes(message(4) + message(5) + message(6))
    assert log.sync(env.w, str(f), DAY) == {"new": 4, "same": 0, "refused": 0, "stuck": 0, "lost": 0}
    assert set(current(env, s)) == {f"m-{i}" for i in range(1, 7)}


def test_append_a_file_without_one_readable_line(env, tmp_path):
    """There is no last id to look for: the position still holds while nothing changed, and a replacement is reported."""
    f, s = tmp_path / "a.jsonl", log.SOURCE
    f.write_bytes(b"{broken}\n")
    assert log.sync(env.w, str(f), DAY)["stuck"] == 1
    at = bookmark(env, s)
    assert log.sync(env.w, str(f), "2026-12-10") == {"new": 0, "same": 0, "refused": 0, "stuck": 1, "lost": 0} and bookmark(env, s) == at
    f.write_bytes(X)
    assert log.sync(env.w, str(f), DAY) == {"new": 1, "same": 0, "refused": 0, "stuck": 0, "lost": 2}         # the broken line and the unknown rest


def test_append_interrupted_after_a_change(env, tmp_path, monkeypatch):
    """Rotated with an unread line, and the new file has a broken one: killed before or after each batch, the end is the same."""
    monkeypatch.setattr(log, "PAGE", 2)
    f, base, n = tmp_path / "a.jsonl", log.SOURCE, 0

    def run(source: str, k: int, accepted: bool) -> bool:
        monkeypatch.setattr(log, "SOURCE", source)
        (tmp_path / "a.jsonl.1").unlink(missing_ok=True)
        f.write_bytes(b"{broken}\n" + X + Y)
        log.sync(env.w, str(f), DAY)
        with open(f, "ab") as out:
            out.write(Q)
        f.rename(tmp_path / "a.jsonl.1")
        f.write_bytes(message(4) + b"{broken}\n" + message(5) + message(6))
        try:
            log.sync(Dying(env.w, k, accepted), str(f), DAY)
        except Killed:
            log.sync(env.w, str(f), DAY)
            return True
        return False
    assert not run(f"{base}/whole", 99, False)
    want, at = said(env, f"{base}/whole"), bookmark(env, f"{base}/whole")
    assert len(want) == 6 and at["a.jsonl"]["lost"]["n"] == 1 and len(at["a.jsonl"]["stuck"]) == 1
    for accepted in (False, True):
        k = 1
        while run(source := f"{base}/{k}{accepted}", k, accepted):
            assert said(env, source) == want and bookmark(env, source) == at, source
            k, n = k + 1, n + 1
    assert n >= 6


def test_append_an_error_after_a_rotation_counts_nothing_twice(env, tmp_path, monkeypatch):
    """The old file is finished, then the new one cannot be read: the bookmark still names the old file's broken line, once."""
    f, s, real, calls = tmp_path / "a.jsonl", log.SOURCE, log.take, []
    f.write_bytes(X + b"{broken}\n")
    log.sync(env.w, str(f), DAY)
    at = bookmark(env, s)["a.jsonl"]
    f.rename(tmp_path / "a.jsonl.1")
    f.write_bytes(Y)

    def take(*args):
        calls.append(args)
        if len(calls) == 2:
            raise OSError("the disk went away")
        return real(*args)
    monkeypatch.setattr(log, "take", take)
    with pytest.raises(SystemExit):
        log.sync(env.w, str(f), DAY)
    assert bookmark(env, s)["a.jsonl"] == {**at, "down": {"day": DAY, "why": "cannot read the file: OSError"}}
    assert log.sync(env.w, str(f), DAY) == {"new": 1, "same": 0, "refused": 0, "stuck": 0, "lost": 1}


def test_append_the_fingerprint_needs_the_token(env, tmp_path):
    """The bookmark outlives an erasure, so nobody may test guesses with it. A new token costs one more reading and stores nothing twice."""
    f, s = tmp_path / "a.jsonl", log.SOURCE
    f.write_bytes(X)
    log.sync(env.w, str(f), DAY)
    before = bookmark(env, s)["a.jsonl"]["before"]
    assert before == hmac.new(env.w.headers["Authorization"].encode(), X, "sha256").hexdigest() != hashlib.sha256(X).hexdigest()
    with env.pool.connection() as conn:
        device = auth.create_device(conn, "paired again", "test")
        token = auth.create_token(conn, device, ["write"])
    again = Client(token=token, http=env.w.http)
    assert log.sync(again, str(f), DAY) == {"new": 0, "same": 1, "refused": 0, "stuck": 0, "lost": 0}
    assert bookmark(env, s)["a.jsonl"]["before"] != before and len(rows(env, s)) == 1
    assert log.sync(again, str(f), DAY)["same"] == 0


def test_append_two_files_and_a_missing_one(env, tmp_path):
    """Two files share one source: their entries stay apart, and a message in both is one record."""
    a, b, s = tmp_path / "a.jsonl", tmp_path / "b.jsonl", log.SOURCE
    a.write_bytes(message(1) + message(2))
    b.write_bytes(message(1) + message(3))
    log.sync(env.w, str(a), DAY)
    assert log.sync(env.w, str(b), DAY) == {"new": 1, "same": 1, "refused": 0, "stuck": 0, "lost": 0}
    at = bookmark(env, s)
    assert set(at) == {"a.jsonl", "b.jsonl"} and len(rows(env, s)) == 3
    b.unlink()
    with pytest.raises(SystemExit, match="FileNotFoundError"):
        log.sync(env.w, str(b), DAY)
    assert bookmark(env, s) == {**at, "b.jsonl": {**at["b.jsonl"], "down": {"day": DAY, "why": "cannot read the file: FileNotFoundError"}}}
    assert log.sync(env.w, str(a), DAY)["new"] == 0 and "down" in bookmark(env, s)["b.jsonl"]


def test_append_read_error_in_the_middle_keeps_the_position(env, tmp_path, monkeypatch):
    """The second page cannot be read: the bookmark names only what was accepted."""
    monkeypatch.setattr(log, "PAGE", 2)
    f = tmp_path / "a.jsonl"
    f.write_bytes(b"".join(message(i) for i in range(1, 6)))
    real, calls = log.record, []

    def record(line: bytes) -> dict:
        calls.append(line)
        if len(calls) == 4:
            raise OSError("the disk went away")
        return real(line)
    monkeypatch.setattr(log, "record", record)
    with pytest.raises(SystemExit):
        log.sync(env.w, str(f), DAY)
    assert set(current(env, log.SOURCE)) == {"m-1", "m-2"} and bookmark(env, log.SOURCE)["a.jsonl"]["offset"] == len(message(1) + message(2))
    assert log.sync(env.w, str(f), DAY)["new"] == 3 and len(rows(env, log.SOURCE)) == 5


# ───────────── interrupted runs ─────────────

class Killed(BaseException):
    """Not an Exception: nothing in a collector can catch it, as with a killed process."""


class Dying(Client):
    """Dies at the nth batch: before it is sent, or after it was accepted and before the answer is read."""

    def __init__(self, real: Client, n: int, accepted: bool):
        self.http, self.headers, self.left, self.accepted = real.http, real.headers, n, accepted

    def put_batch(self, jsonl: bytes, compress: bool = True) -> dict:
        self.left -= 1
        if self.left == 0:
            if self.accepted:
                super().put_batch(jsonl, compress)
            raise Killed
        return super().put_batch(jsonl, compress)


def make_source(name: str, tmp_path: Path):
    """(module, path, sync(client)) for a source of five items and one that is refused."""
    now = ms("2026-12-09T12:00:00")
    if name == "monotonic_ids":
        f = tasks(tmp_path / "tasks.sqlite", task(1), task(2), task(3, t="never"), task(4), task(7), task(8))
        return ids, f, lambda c: ids.sync(c, str(f), DAY)
    if name == "time_window":
        bad = {k: v for k, v in visit("bad", "2026-12-09T10:02:30+00:00").items() if k != "title"}
        f = tmp_path / "visits.json"
        answer(f, bad, *(visit(str(i), f"2026-12-09T10:0{i}:00+00:00") for i in range(5)))
        return window, f, lambda c: window.sync(c, str(f), now, DAY)
    if name == "snapshot":
        d = tmp_path / "cards"
        for i in range(5):
            card(d, f"c-{i}")
        (d / "c-9.json").write_text("{")
        return cards, d, lambda c: cards.sync(c, str(d), now, DAY)
    f = tmp_path / "a.jsonl"
    f.write_bytes(message(1) + message(2) + b"{broken}\n" + message(3) + message(4) + message(5))
    return log, f, lambda c: log.sync(c, str(f), DAY)


NAMES = ["monotonic_ids", "time_window", "snapshot", "append_only"]


@pytest.mark.parametrize("name", NAMES)
def test_interrupted_at_every_batch(env, tmp_path, monkeypatch, name):
    """Killed before or after each batch, then run again: the ledger and the bookmark are those of an uninterrupted run.
    Going back to the first bookmark, as after losing a local copy, stores nothing twice."""
    module, _, sync = make_source(name, tmp_path)
    monkeypatch.setattr(module, "PAGE", 2)
    base = module.SOURCE

    def position(source: str) -> dict:
        return json.loads(json.dumps(bookmark(env, source), sort_keys=True), object_hook=lambda d: {k: v for k, v in d.items() if k != "scan_ms"})

    monkeypatch.setattr(module, "SOURCE", f"{base}/whole")
    assert sync(env.w)["new"] == 5
    want, at = said(env, f"{base}/whole", captured=name != "snapshot"), position(f"{base}/whole")
    n = 0
    for accepted in (False, True):
        for k in range(1, 10):
            source = f"{base}/{k}{'after' if accepted else 'before'}"
            monkeypatch.setattr(module, "SOURCE", source)
            try:
                sync(Dying(env.w, k, accepted))
            except Killed:
                n += 1
                sync(env.w)
                assert said(env, source, captured=name != "snapshot") == want and position(source) == at, source
            else:
                break                                                       # the run has fewer than k batches
    assert n >= 6

    monkeypatch.setattr(module, "SOURCE", f"{base}/whole")
    env.w.upload([], cursors={f"{base}/whole": None})
    again = sync(env.w)
    assert (again["new"], again["same"]) == (0, 5) and said(env, f"{base}/whole", captured=name != "snapshot") == want


def one_too_large(name: str, tmp_path: Path):
    """(module, sync(client)) for a source of three items, the second one over 512 KiB."""
    large, now = "x" * 600_000, ms("2026-12-09T12:00:00")
    if name == "monotonic_ids":
        f = tasks(tmp_path / "tasks.sqlite", task(1), task(2, large), task(3))
        return ids, lambda c: ids.sync(c, str(f), DAY)
    if name == "time_window":
        f = answer(tmp_path / "visits.json", *(visit(str(i), f"2026-12-09T10:0{i}:00+00:00", **more) for i, more in ((1, {}), (2, {"title": large}), (3, {}))))
        return window, lambda c: window.sync(c, f, now, DAY)
    if name == "snapshot":
        for i, title in ((1, ""), (2, large), (3, "")):
            card(tmp_path / "cards", f"c-{i}", title)
        return cards, lambda c: cards.sync(c, str(tmp_path / "cards"), now, DAY)
    (tmp_path / "a.jsonl").write_bytes(message(1) + message(2, large) + message(3))
    return log, lambda c: log.sync(c, str(tmp_path / "a.jsonl"), DAY)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("found_by", ["collector", "server"])
def test_every_example_sets_one_refused_item_aside(env, tmp_path, monkeypatch, name, found_by):
    module, sync = one_too_large(name, tmp_path)
    if found_by == "server":
        monkeypatch.setattr(module, "MAX_PAYLOAD_BYTES", 1 << 30)
    result = sync(env.w)
    assert (result["new"], result["stuck"], result["lost"]) == (2, 1, 0) and len(current(env, module.SOURCE)) == 2
    assert len(of_status(env, module.SOURCE)["stuck"]) == 1
    result = sync(env.w)
    assert (result["new"], result["stuck"], result["lost"]) == (0, 1, 0) and len(rows(env, module.SOURCE)) == 2


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("why, status", [("the header", 422), ("the token", 403), ("the source", 403), ("the size", 413)])
def test_every_example_stops_when_the_whole_batch_is_refused(env, tmp_path, monkeypatch, name, why, status):
    """No record is at fault, so none is set aside: the run ends, the bookmark stays, and the next run delivers everything."""
    module, sync = one_too_large(name, tmp_path)
    settings, real, limit = env.http.app.state.settings, env.w.put_batch, env.http.app.state.settings.max_batch_bytes
    env.w.upload([], cursors={module.SOURCE: {"another": {"at": 1}}})
    if why == "the header":
        monkeypatch.setattr(env.w, "put_batch", lambda jsonl, *a, **k: real(re.sub(rb'"cursors": ?\{', b'"cursors":[],"x":{', jsonl, count=1), *a, **k))
    elif why == "the token":
        monkeypatch.setattr(env.w, "put_batch", lambda *a, **k: Client(token=env.r.headers["Authorization"].removeprefix("Bearer "), http=env.w.http).put_batch(*a, **k))
    elif why == "the source":
        decide(env, module.SOURCE, RETAIN, HERE, DENY)
    else:
        object.__setattr__(settings, "max_batch_bytes", 100)                # the settings are frozen; this instance belongs to this test
    with pytest.raises(UploadError) as e:
        sync(env.w)
    assert e.value.status == status and rows(env, module.SOURCE) == [] and kept(env, module.SOURCE)["cursor"] == {"another": {"at": 1}}
    assert (e.value.body.get("error") == "not_authorized") == (why == "the source")
    monkeypatch.setattr(env.w, "put_batch", real)
    object.__setattr__(settings, "max_batch_bytes", limit)
    decide(env, module.SOURCE, RETAIN, HERE, ALLOW)
    assert sync(env.w)["new"] == 2


def one_more(name: str, path: Path) -> None:
    """One more item in the source of make_source."""
    if name == "monotonic_ids":
        tasks(path, task(9))
    elif name == "time_window":
        answer(path, *json.loads(path.read_text()), visit("5", "2026-12-09T10:05:00+00:00"))
    elif name == "snapshot":
        card(path, "c-5")
    else:
        with open(path, "ab") as out:
            out.write(message(6))


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("activity, effect", [(RETAIN, DENY), (ACCESS, REVOKE)], ids=["not kept", "closed to the device"])
def test_every_example_stops_at_a_withheld_bookmark_and_continues_there(env, tmp_path, monkeypatch, name, activity, effect):
    """Withheld is not empty: the run sends nothing at all, and after the approval only what is new since the saved position."""
    module, path, sync = make_source(name, tmp_path)
    assert sync(env.w)["new"] == 5
    row, held, party = kept(env, module.SOURCE), said(env, module.SOURCE), HERE if activity == RETAIN else collector(env)
    one_more(name, path)
    decide(env, module.SOURCE, activity, party, effect)
    with monkeypatch.context() as m:
        m.setattr(env.w, "put_batch", lambda *a, **k: pytest.fail("it sent a batch"))
        with pytest.raises(UploadError) as e:
            sync(env.w)
    assert e.value.status == 403 and [(d["source"], d["activity"]) for d in e.value.body["denied"]] == [(module.SOURCE, activity)]
    assert kept(env, module.SOURCE) == row and said(env, module.SOURCE) == held

    decide(env, module.SOURCE, activity, party, ALLOW)
    assert bookmark(env, module.SOURCE) == row["cursor"]
    assert sync(env.w) == {"new": 1, "same": 5 if name == "time_window" else 0, "refused": 0, "stuck": 1, "lost": 0}     # its overlap


@pytest.mark.parametrize("name", NAMES)
def test_every_example_stops_when_the_source_is_closed_during_a_run(env, tmp_path, monkeypatch, name):
    """The next batch is refused with its bookmark, so the saved position is the one of the last accepted batch, and the next run continues there."""
    module, _, sync = make_source(name, tmp_path)
    monkeypatch.setattr(module, "PAGE", 2)
    real, me, rows_then = env.w.put_batch, collector(env), []

    def put_batch(*args, **more):
        receipt = real(*args, **more)
        if not rows_then:
            rows_then.append(kept(env, module.SOURCE))
            decide(env, module.SOURCE, ACCESS, me, REVOKE)
        return receipt
    monkeypatch.setattr(env.w, "put_batch", put_batch)
    with pytest.raises(UploadError, match="not_authorized"):
        sync(env.w)
    assert kept(env, module.SOURCE) == rows_then[0]
    decide(env, module.SOURCE, ACCESS, me, ALLOW)
    sync(env.w)
    assert len(current(env, module.SOURCE)) == len(rows(env, module.SOURCE)) == 5


class Gate:
    """The service behind a loopback port. The first accepted batch: `then` runs before a single byte of the answer leaves."""

    def __init__(self, app, then):
        self.app, self.then, self.accepted = app, then, []

    async def __call__(self, scope, receive, send):
        async def answer(message):
            if message["type"] == "http.response.start" and scope["path"].startswith("/v1/batches/") and message["status"] == 200:
                self.accepted.append(scope["path"])
                if len(self.accepted) == 1:
                    self.then()
            await send(message)
        await self.app(scope, receive, answer)


@pytest.mark.parametrize("name", NAMES)
def test_killed_before_the_answer(env, tmp_path, name):
    """The script as a process of its own, over real HTTP: killed with SIGKILL when its batch is accepted and it does not know yet.
    The next run ends with exit code 0, stores nothing twice, and the item that is refused did not stop the others."""
    module, path, _ = make_source(name, tmp_path)
    running: list[subprocess.Popen] = []
    started = threading.Event()

    def kill() -> None:
        started.wait(10)
        running[0].send_signal(signal.SIGKILL)
        running[0].wait(10)
    server = uvicorn.Server(uvicorn.Config(Gate(env.http.app, kill), host="127.0.0.1", port=0, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        environ = {**os.environ, "LOCAL_HELPER_URL": f"http://127.0.0.1:{port}", "LOCAL_HELPER_TOKEN": env.w.headers["Authorization"].removeprefix("Bearer "),
                   "PYTHONPATH": str(ROOT)}
        command = [sys.executable, str(SCRIPTS / f"{name}.py"), str(path)]
        running.append(subprocess.Popen(command, env=environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        started.set()
        out, err = running[0].communicate(timeout=30)
        assert (running[0].returncode, out) == (-signal.SIGKILL, ""), err
        held, at = said(env, module.SOURCE), bookmark(env, module.SOURCE)
        assert len(held) == 5 and at

        done = subprocess.run(command, env=environ, capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        result = json.loads(done.stdout)
        assert (result.get("a.jsonl") or result)["new"] == 0 and (result.get("a.jsonl") or result)["stuck"] == 1
        assert said(env, module.SOURCE) == held

        # a source it cannot read ends the process with an error and says so in the status
        shutil.move(path, tmp_path / "elsewhere")
        gone = subprocess.run(command, env=environ, capture_output=True, text=True, timeout=30)
        assert gone.returncode == 1 and "cannot" in gone.stderr and "Traceback" not in gone.stderr
        assert any("cannot" in s for s in of_status(env, module.SOURCE)["stuck"]) and said(env, module.SOURCE) == held
    finally:
        server.should_exit = True
        thread.join(10)


def test_no_answer_at_all(env, tmp_path):
    """Nobody listens: the run ends with the network error. The same bytes, sent again after a lost answer, are a duplicate."""
    f = tasks(tmp_path / "tasks.sqlite", task(1))
    with pytest.raises(httpx.ConnectError):
        ids.sync(Client("http://127.0.0.1:9", "x"), str(f), DAY)
    raw = json.dumps(rec()).encode()
    first = env.w.put_batch(raw)
    assert env.w.put_batch(raw) == {**first, "status": "duplicate"} and len(rows(env, "mac:example")) == 1
