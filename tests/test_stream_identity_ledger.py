"""collectors/streams.py, the conditional bookmark and `local-helper confirm` against the real service, the real erasure and a test database
(LOCAL_HELPER_TEST_DSN).

The invented browser and its collector come from tests/test_stream_identity.py, which covers the decisions without a database.
Here: what the server stores or refuses as a whole. Items are compared by kind and ext_id: history and bookmarks both number their rows from 1."""

from __future__ import annotations

import decimal
import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from conftest import DSN
from test_collector_contract import bookmark, collector, decide, entry, kept, of_status, rows
from test_mail_collector import FakeImap
from test_stream_identity import (CONTEXTS, DAY, LATER, LOSSY, NOT_TEXT, OTHER, SHARED, SOURCE, A, B, T, clear, collect, counts, item, left, library, opened,
                                  reuse, sql, start)

from collectors.imap_mail import sync_mailbox
from collectors.streams import Found, Pending, open_stream
from local_helper import auth, authorization, cli, erase, ingest
from local_helper.authorization import ACCESS, ALLOW, ANY, COLLECT, DENY, DISCLOSE, HERE, RETAIN, REVOKE
from local_helper.client import Client, UploadError, bookmark_version
from local_helper.config import Settings
from local_helper.erase import Scope


@pytest.fixture()
def owner(env, monkeypatch, capsys):
    """The owner's command, as typed. A refusal is a ValueError with what it printed."""
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls: Settings(dsn=DSN)))

    def confirm(*ask: str, outside: tuple = ()) -> None:
        capsys.readouterr()
        if cli.main(["confirm", *ask, *(x for s in outside for x in ("--outside", s))]):
            raise ValueError(capsys.readouterr().err)
    return confirm


def items(env, source: str = SOURCE) -> dict[tuple[str, str], list[str]]:
    """Every readable item of a source by kind and ext_id, with the title of each of its versions."""
    out: dict = {}
    for r in rows(env, source):
        if not r["erased_by"]:
            out.setdefault((r["kind"], r["ext_id"]), []).append(r["payload"]["title"])
    return out


def positions(env, source: str = SOURCE) -> dict[str, int]:
    return {k: v["id"] for k, v in bookmark(env, source).items()}


def another_device(env) -> Client:
    with env.pool.connection() as conn, conn.transaction():
        return Client(token=auth.create_token(conn, auth.create_device(conn, "another device", "server"), ["write"]), http=env.http)


class Overtaken(Client):
    """The same token. `hook` runs once, after the bookmark was read and before the batch leaves."""
    hook = None

    def put_batch(self, jsonl: bytes, compress: bool = True) -> dict:
        if hook := self.hook:
            self.hook = None
            hook()
        return super().put_batch(jsonl, compress)


def overtaken(env, hook) -> Overtaken:
    c = Overtaken(token=env.w.headers["Authorization"].removeprefix("Bearer "), http=env.http)
    c.hook = hook
    return c


def held(env, source: str = SOURCE) -> tuple:
    """Everything a refused batch must leave as it was."""
    root = Path(env.ctx.blobs.root)
    return (rows(env, source), kept(env, source), env.scalar("SELECT count(*) FROM batches"), env.scalar("SELECT array_agg(sha256 ORDER BY sha256) FROM blobs"),
            sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()))


def visit(ext_id: str, *files: bytes) -> dict:
    return {"source": SOURCE, "kind": "browser.history", "ext_id": ext_id, "t_event_ms": T, "t_captured_ms": T, "payload": {"title": ext_id},
            "blobs": [{"sha256": hashlib.sha256(f).hexdigest(), "role": "original"} for f in files]}


def erase_first_minute(env) -> dict:
    lo, hi = (datetime.fromtimestamp((T + ms) / 1000, timezone.utc) for ms in (0, 30_000))
    return erase.execute(env.pool, env.ctx.blobs, Scope(lo, hi, source=SOURCE), by="test", screenpipe=None)


# ───────────── identity ─────────────

def test_accounts_streams_and_a_new_library(env, owner, tmp_path):
    old, new = "2026-01-01", "2026-06-01"
    one, two = library(tmp_path / "one", old, "a1", "a2", marks=("m1",)), library(tmp_path / "two", old, "b1")
    assert counts(start(owner, env.w, one)) == (2, 0, 0) and counts(collect(env.w, one, stream="bookmarks")) == (1, 0, 0)
    assert counts(start(owner, env.w, two, OTHER, account="account-2")) == (1, 0, 0)
    first = {item(old, 1): ["a1"], item(old, 2): ["a2"], item(old, 1, "bookmarks"): ["m1"]}
    assert items(env) == first and items(env, OTHER) == {item(old, 1): ["b1"]}
    assert positions(env) == {"history": 2, "bookmarks": 1} and positions(env, OTHER) == {"history": 1}
    assert (entry(env, SOURCE)["record_count"], entry(env, OTHER)["record_count"]) == (3, 1)

    library(one, new, "new 1", "new 2", "new 3", t=T + 10**9)
    assert counts(collect(env.w, one)) == (3, 0, 0)
    both = first | {item(new, i): [f"new {i}"] for i in (1, 2, 3)}
    assert items(env) == both and positions(env) == {"history": 3, "bookmarks": 1}

    # replay: nothing after the position, then everything again from a cleared bookmark
    assert counts(collect(env.w, one)) == (0, 0, 0)
    clear(env.w)
    with pytest.raises(Pending, match="书签里没有这条流"):
        collect(env.w, one)
    assert entry(env, SOURCE)["cursor"] is None
    assert counts(start(owner, env.w, one)) == (0, 3, 0) and items(env) == both and len(rows(env, SOURCE)) == 6
    assert items(env, OTHER) == {item(old, 1): ["b1"]} and positions(env, OTHER) == {"history": 1}


def test_an_unknown_library_is_shown_and_moves_nothing(env, owner, tmp_path):
    f = library(tmp_path / "f", "2026-01-01", "a1")
    start(owner, env.w, f)
    at = bookmark(env, SOURCE)["history"]
    library(f, None, "x1", "x2")
    with pytest.raises(Pending, match="哪一个库"):
        collect(env.w, f)
    assert bookmark(env, SOURCE)["history"] == {**at, "down": {"day": DAY, "why": "说不出现在是哪一个库"}} and items(env) == {item("2026-01-01", 1): ["a1"]}
    assert of_status(env, SOURCE)["stuck"] == [f"history 整个停住了（{DAY} 起）：说不出现在是哪一个库"]
    library(f, "2026-01-01", "a1", "a2")
    assert counts(collect(env.w, f)) == (1, 0, 0) and of_status(env, SOURCE)["stuck"] == []


def test_another_device_does_not_take_over(env, owner, tmp_path):
    f, copy = library(tmp_path / "f", "2026-01-01", "a1"), library(tmp_path / "copy", "2026-01-01", "a1", "from the copy")
    start(owner, env.w, f)
    before, second = kept(env, SOURCE), another_device(env)
    with pytest.raises(Pending, match="另一台设备"):
        collect(second, copy)
    assert kept(env, SOURCE) == before
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    assert counts(collect(env.w, f)) == (1, 0, 0)
    assert counts(start(owner, second, f)) == (0, 0, 0) and positions(env) == {"history": 2}
    with pytest.raises(Pending, match="另一台设备"):
        collect(env.w, f)
    assert items(env) == {item("2026-01-01", 1): ["a1"], item("2026-01-01", 2): ["a2"]}


def test_a_known_erasure_holds_for_a_new_library_and_a_new_id_waits(env, owner, tmp_path):
    f, renamed, old, new = library(tmp_path / "f", "2026-01-01", "secret", "kept"), "mac-a:browser:new-name", "2026-01-01", "2026-06-01"
    start(owner, env.w, f)
    assert erase_first_minute(env)["records"] == {"browser.history": 1} and items(env) == {item(old, 2): ["kept"]}

    # the rebuilt library holds the same visits under new ids
    library(f, new, "secret", "kept", "later")
    want = {item(old, 2): ["kept"], item(new, 2): ["kept"], item(new, 3): ["later"]}
    assert counts(collect(env.w, f)) == (2, 0, 1) and items(env) == want and positions(env) == {"history": 3}

    # under another source id nothing is sent, and calling it a new source is not enough
    with pytest.raises(Pending, match="接着用原来的来源编号") as e:
        collect(env.w, f, renamed)
    with pytest.raises(ValueError, match=f"--outside {SOURCE}"):
        owner(*e.value.ask)
    with pytest.raises(Pending):
        collect(env.w, f, renamed)
    assert entry(env, renamed) is None and items(env) == want and counts(collect(env.w, f)) == (0, 0, 0)

    # the separate decision, by name. The first source keeps its erasure
    owner(*e.value.ask, outside=(SOURCE,))
    assert (entry(env, renamed)["last_received"], items(env, renamed)) == (None, {})
    assert counts(collect(env.w, f, renamed)) == (3, 0, 0) and items(env) == want
    assert set(bookmark(env, renamed)["history"]) == {"device", "account", "library", "past", "conditional", "id", "t"}       # the answer is used up

    # section 13 of the contract: a collector that does not ask is still accepted under any id
    raw = {"source": "mac-a:browser:any", "kind": "browser.history", "ext_id": "1", "t_event_ms": T, "t_captured_ms": T, "payload": {"title": "secret"}}
    assert counts(env.w.upload([raw])) == (1, 0, 0)


def test_what_the_command_refuses(env, owner, tmp_path):
    f, code = library(tmp_path / "f", "2026-01-01", "a1"), "0123456789abcdef"
    for ask in ((SOURCE, "history", "device", code), (SOURCE, "history", "new-source", "short"), ("a b", "history", "new-source", code)):
        with pytest.raises(ValueError):
            owner(*ask)
    decide(env, OTHER, DISCLOSE, ANY, DENY)                                        # a decision limited to another source counts like an erasure
    with pytest.raises(Pending) as e:
        collect(env.w, f)
    with pytest.raises(ValueError, match=f"--outside {OTHER}"):
        owner(*e.value.ask)
    assert kept(env, SOURCE) is None
    owner(*e.value.ask, outside=(OTHER,))
    assert counts(collect(env.w, f)) == (1, 0, 0)
    with pytest.raises(ValueError, match="不是新的来源"):
        owner(SOURCE, "bookmarks", "new-source", code)
    env.w.upload([], cursors={"mac:list": [1]})
    with pytest.raises(ValueError, match="不是一条流一项"):
        owner("mac:list", "history", "new-stream", code)
    assert bookmark(env, "mac:list") == [1]


@pytest.mark.parametrize("started", [False, True], ids=["new source", "established stream"])
def test_the_owner_chooses_another_writer_before_the_batch_leaves(env, owner, tmp_path, started):
    f, second, born = library(tmp_path / "f", "2026-01-01", "a1"), another_device(env), "2026-01-01"
    if started:
        start(owner, another_device(env), f)
        sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    claim, asks, before = "device" if started else "new-source", [], items(env)
    for client in (env.w, second):
        with pytest.raises(Pending) as e:
            collect(client, f)
        asks.append(e.value.ask)
    owner(*asks[0])
    with pytest.raises(Pending, match="本人"):
        collect(overtaken(env, lambda: owner(*asks[1])), f)
    assert bookmark(env, SOURCE)["history"][ingest.CONFIRMED] == {claim: asks[1][3]} and items(env) == before
    with pytest.raises(Pending) as e:                                              # its next run asks, and leaves the answer for the other one
        collect(env.w, f)
    assert e.value.ask[2] == claim and bookmark(env, SOURCE)["history"][ingest.CONFIRMED] == {claim: asks[1][3]}
    assert counts(collect(second, f)) == (1, 0, 0) and positions(env) == {"history": 2 if started else 1}
    assert items(env) == {item(born, 1): ["a1"], **({item(born, 2): ["a2"]} if started else {})}


def test_the_active_writer_leaves_a_transfer_to_the_one_it_is_for(env, owner, tmp_path):
    f, second = library(tmp_path / "f", "2026-01-01", "a1"), another_device(env)
    start(owner, env.w, f)
    with pytest.raises(Pending) as ask:
        collect(second, f)
    owner(*ask.value.ask)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    before = held(env)
    with pytest.raises(Pending, match="本人确认过") as back:
        collect(env.w, f)
    assert held(env) == before and back.value.ask[2] == "device"
    owner(*back.value.ask)                                                         # the owner changes the answer: it stays with the first one
    with pytest.raises(Pending, match="另一台设备"):
        collect(second, f)
    assert counts(collect(env.w, f)) == (1, 0, 0) and counts(start(owner, second, f)) == (0, 0, 0) and positions(env) == {"history": 2}


def test_a_library_that_returns_is_checked_at_the_position_it_was_left_at(env, owner, tmp_path):
    a, b, old, new = library(tmp_path / "a", "2026-01-01", "first"), library(tmp_path / "b", "2026-06-01", "b1"), "2026-01-01", "2026-06-01"
    start(owner, env.w, a)
    collect(env.w, b)
    want = {item(old, 1): ["first"], item(new, 1): ["b1"]}
    for change, why in ((f"UPDATE history SET t = {T + 77}, title = 'another event'", "编号却重新用过"), ("DELETE FROM history", "看不出")):
        sql(a, change)
        with pytest.raises(Pending, match=why) as e:
            collect(env.w, a)
        assert e.value.ask is None and items(env) == want and positions(env) == {"history": 1}
        assert counts(collect(env.w, b)) == (0, 0, 0)                              # the current library goes on
    assert counts(start(owner, env.w, library(a, old, "first"))) == (0, 1, 0) and items(env) == want


@pytest.mark.parametrize("every, changed", [(False, 3), (True, 3), (True, 2)], ids=["the last row", "every row", "a row before the last"])
def test_an_interrupted_replay_is_still_checked_at_the_old_position(env, owner, tmp_path, every, changed):
    """A is back and one row of its replay is stored. Before, that page replaced the position A was left at, and the reused number became a version."""
    a, b = library(tmp_path / "a", A, "a1", "a2", "a3", marks=("m1",)), library(tmp_path / "b", B, "b1")
    start(owner, env.w, a, every=every)
    collect(env.w, b)
    assert counts(start(owner, env.w, a, page=1, every=every)) == (0, 1, 0) and positions(env) == {"history": 1}
    good, before = a.read_bytes(), rows(env, SOURCE)
    assert len(before) == 4 and left(bookmark(env, SOURCE)) == [3]
    reuse(a, changed)
    for _ in range(2):
        with pytest.raises(Pending, match="编号却重新用过") as e:
            collect(env.w, a, every=every)
        assert e.value.ask is None and rows(env, SOURCE) == before and positions(env) == {"history": 1} and left(bookmark(env, SOURCE)) == [3]
    assert [("history 整个停住了" in x, "编号却重新用过" in x) for x in of_status(env, SOURCE)["stuck"]] == [(True, True)]
    assert counts(collect(env.w, a, stream="bookmarks")) == (1, 0, 0)              # the other stream goes on

    a.write_bytes(good)
    before = rows(env, SOURCE)
    assert counts(collect(env.w, a, every=every)) == (0, 2, 0) and rows(env, SOURCE) == before and positions(env) == {"history": 3, "bookmarks": 1}
    assert left(bookmark(env, SOURCE)) == [] and left(bookmark(env, SOURCE), B) == [1] and of_status(env, SOURCE)["stuck"] == []


@pytest.mark.parametrize("changed", [1, 3, None], ids=["the replay's position", "the first position", "unchanged"])
def test_a_library_that_is_left_again_before_its_replay_caught_up(env, owner, tmp_path, changed):
    a, b = library(tmp_path / "a", A, "a1", "a2", "a3"), library(tmp_path / "b", B, "b1")
    start(owner, env.w, a)
    collect(env.w, b)
    before = rows(env, SOURCE)
    for _ in range(2):
        assert counts(start(owner, env.w, a, page=1)) == (0, 1, 0) and left(bookmark(env, SOURCE)) == [3]
        assert counts(start(owner, env.w, b)) == (0, 1, 0) and left(bookmark(env, SOURCE)) == [1, 3]
    if changed:
        reuse(a, changed)
        with pytest.raises(Pending, match="编号却重新用过") as e:
            collect(env.w, a)
        assert e.value.ask is None and counts(collect(env.w, b)) == (0, 0, 0) and left(bookmark(env, SOURCE)) == [1, 3]
    else:
        sql(a, f"INSERT INTO history (t, title) VALUES ({T + 180_000}, 'a4')")
        assert counts(start(owner, env.w, a, land=True)) == (0, 1, 0) and left(bookmark(env, SOURCE)) == [3]
        assert counts(collect(env.w, a, land=True)) == (0, 2, 0) and left(bookmark(env, SOURCE)) == []
        assert rows(env, SOURCE) == before and counts(collect(env.w, a, land=True)) == (1, 0, 0) and positions(env) == {"history": 4}
        return
    assert rows(env, SOURCE) == before


def test_two_writers_during_a_replay(env, owner, tmp_path):
    a, b = library(tmp_path / "a", A, "a1", "a2", "a3"), library(tmp_path / "b", B, "b1")
    start(owner, env.w, a)
    collect(env.w, b)
    start(owner, env.w, a, page=1)
    before = rows(env, SOURCE)
    with pytest.raises(Pending, match="别的进程"):                                  # it would have caught up, the other one stored less
        collect(overtaken(env, lambda: collect(env.w, a, page=1)), a)
    assert positions(env) == {"history": 2} and left(bookmark(env, SOURCE)) == [3] and rows(env, SOURCE) == before
    with pytest.raises(Pending, match="别的进程"):                                  # one that was opened in A before the library changed
        collect(overtaken(env, lambda: start(owner, env.w, b)), a)
    assert positions(env) == {"history": 1} and left(bookmark(env, SOURCE)) == [2, 3] and rows(env, SOURCE) == before


def test_two_streams_with_one_kind_and_the_same_numbers(env, owner, tmp_path):
    start(owner, env.w, library(tmp_path / "f", "2026-01-01", "a1"))
    one, two = (open_stream(env.w, SOURCE, name, Found("account-1", "2026-01-01", lambda _: True), DAY) for name in ("inbox", "outbox"))
    for s in (one, two):
        assert s.save([{"source": SOURCE, "kind": "message", "ext_id": s.ext_id(1), "t_event_ms": T, "t_captured_ms": T, "payload": {"title": s.name}}], {"id": 1})["new"] == 1
    assert {k: v for k, v in items(env).items() if k[0] == "message"} == {("message", one.ext_id(1)): ["inbox"], ("message", two.ext_id(1)): ["outbox"]}


@pytest.mark.unapproved
@pytest.mark.parametrize("effect, expires", [(DENY, None), (REVOKE, None), (ALLOW, datetime(2026, 1, 1, tzinfo=timezone.utc))], ids=["denied", "withdrawn", "expired"])
@pytest.mark.parametrize("every", [False, True], ids=["this device", "every device"])
@pytest.mark.parametrize("general", [None, (REVOKE, None), (ALLOW, datetime(2026, 1, 1, tzinfo=timezone.utc))],
                         ids=["nothing general", "general withdrawn", "general expired"])
def test_a_new_id_does_not_reopen_a_closed_source(env, owner, tmp_path, effect, expires, every, general):
    """Only collecting and keeping are allowed, for every source. The old one is closed to the device. About the new one nothing was said, so it would be open.
    general: what is left of a decision about access for every source and every device. It closes nothing by itself."""
    f, third = library(tmp_path / "f", "2026-01-01", "a1"), "mac-a:browser:account-3"
    for activity in (COLLECT, RETAIN):
        decide(env, ANY, activity, HERE, ALLOW)
    start(owner, env.w, f)
    start(owner, env.w, f, third, account="account-3")
    with env.pool.connection() as conn:
        authorization.decide(conn, SOURCE, ACCESS, ANY if every else collector(env), effect, expires)
        if general:
            authorization.decide(conn, ANY, ACCESS, ANY, *general)
    decided, before = env.scalar("SELECT count(*) FROM permissions"), kept(env, SOURCE)
    with pytest.raises(UploadError, match="not_authorized"):
        collect(env.w, f)
    with pytest.raises(Pending) as e:
        collect(env.w, f, OTHER)
    with pytest.raises(ValueError, match=f"--outside {SOURCE}"):
        owner(*e.value.ask)
    assert entry(env, OTHER) is None and counts(collect(env.w, f, third, account="account-3")) == (0, 0, 0)
    owner(*e.value.ask, outside=(SOURCE,))
    assert counts(collect(env.w, f, OTHER)) == (1, 0, 0)
    with pytest.raises(UploadError, match="not_authorized"):                       # the acknowledgement opens nothing: the old one is as closed as before
        collect(env.w, f)
    assert (env.scalar("SELECT count(*) FROM permissions"), kept(env, SOURCE)) == (decided, before)


# ───────────── what JSON would turn into something else ─────────────

def test_only_text_or_an_integer_is_an_id(env, owner):
    s = opened(owner, env.w)
    s.save([], {"id": 0})
    before = held(env)
    for wrong in (*NOT_TEXT, None, ""):
        with pytest.raises(ValueError, match="编号"):
            s.save([visit(s.ext_id("False")), visit(s.ext_id(wrong))], {"id": 2})
    assert held(env) == before
    good = ("False", 12, 0, "0012", " 12 ")
    assert s.save([visit(s.ext_id(n)) for n in good], {"id": 2})["new"] == len(good) and set(items(env)) == {item(A, n) for n in good}
    assert s.save([visit(s.ext_id(n)) for n in ("12", "0")], {"id": 2})["same"] == 2 and positions(env) == {"history": 2}


def test_only_text_names_a_source_a_stream_an_account_or_a_library(env, owner):
    opened(owner, env.w, "1").save([], {"id": 9})
    late, before, good = opened(owner, env.w, "2"), held(env), (SOURCE, "1", "account-1", A)
    for i in range(4):
        for wrong in (1, *NOT_TEXT):
            source, name, account, born = *good[:i], wrong, *good[i + 1:]
            with pytest.raises(ValueError, match="文字"):
                open_stream(env.w, source, name, Found(account, born, lambda _: True), DAY)
    late.name = 1                                                                  # changed after it was opened
    with pytest.raises(ValueError, match="文字"):
        late.save([], {"id": 2})
    assert held(env) == before and opened(owner, env.w, "1").state == {"id": 9}


@pytest.mark.parametrize("context", CONTEXTS.values(), ids=CONTEXTS)
def test_the_callers_decimal_context_changes_no_position(env, owner, context):
    for born, n in ((A, 123457000), (B, 1)):
        opened(owner, env.w, born=born).save([], {"id": n})
    s = opened(owner, env.w)
    with decimal.localcontext(context):
        s.save([], {"id": 123456789.25, "x": [1e16, -0.0, 5e-324]})
        s.save([], {"id": 123456789.25, "x": [1e16, -0.0, 5e-324]})                # what came back is what it expects
    assert json.dumps([bookmark(env, SOURCE)["history"][k] for k in ("id", "x")]) == "[123456789.25, [10000000000000000, 0.0, 5e-324]]"
    assert s.unreached == [{"id": 123457000}] and left(bookmark(env, SOURCE)) == [123457000]
    with decimal.localcontext(context):
        s.save([], {"id": 123457000})
    assert s.unreached == left(bookmark(env, SOURCE)) == [] and positions(env) == {"history": 123457000}


def test_a_key_that_is_not_text_is_not_saved(env, owner):
    s = opened(owner, env.w)
    s.save([], {"id": 1})
    before = held(env)
    for lossy in LOSSY:
        with pytest.raises(ValueError, match="每一层的键"):
            s.save([], {"id": 2, **lossy})
    assert held(env) == before
    opened(owner, env.w, "bookmarks").save([], {"id": 5})
    good = {"id": 2, "ids": {"1": 9, "2": [{"": 1}]}, "stuck": {"42": "why"}}
    s.save([], good)
    assert opened(owner, env.w).state == good and positions(env) == {"history": 2, "bookmarks": 5}


# ───────────── the conditional bookmark ─────────────

def test_a_refused_batch_leaves_nothing(env):
    """No record, no batch, no bookmark, and no file of its own. A file that a stored record uses stays."""
    shared, own = b"used by a stored record", b"only in the refused batch"
    data = {hashlib.sha256(f).hexdigest(): (f, "text/plain") for f in (shared, own)}
    env.w.upload([visit("first", shared)], {k: v for k, v in data.items() if v[0] == shared}, cursors={SOURCE: {"history": {"id": 1}}})
    stale = bookmark_version(env.w.exchange([SOURCE]), SOURCE)
    env.w.upload([], cursors={SOURCE: {"history": {"id": 1}, "bookmarks": {"id": 5}}})
    before = held(env)
    with pytest.raises(UploadError) as e:
        env.w.upload([visit("second", shared, own), visit("third")], data, cursors={SOURCE: {"history": {"id": 3}}}, if_cursors={SOURCE: stale})
    assert (e.value.status, e.value.body) == (409, {"error": "bookmark_changed", "sources": [SOURCE]}) and held(env) == before

    # asked again and merged: the file that went with the refused batch is sent again
    fresh = bookmark_version(env.w.exchange([SOURCE]), SOURCE)
    assert env.w.upload([visit("second", shared, own), visit("third")], data, cursors={SOURCE: {"history": {"id": 3}, "bookmarks": {"id": 5}}},
                        if_cursors={SOURCE: fresh})["new"] == 2
    assert positions(env) == {"history": 3, "bookmarks": 5} and env.scalar("SELECT count(*) FROM blobs") == 2


@pytest.mark.parametrize("known", [False, True], ids=["first writers", "cleared before"])
def test_writers_that_wait_for_the_ledger_together(env, known):
    """All were told the same version and stand in line for the lock. The check happens behind it: one is stored, the others leave nothing."""
    if known:
        env.w.upload([], cursors={SOURCE: None})
    version, device, out = bookmark_version(env.w.exchange([SOURCE]), SOURCE), collector(env), {}
    assert (version == "new") is not known

    def put(n: int) -> None:
        head = {"local_helper_batch": 2, "created_ms": T, "cursors": {SOURCE: {"history": {"id": n}}}, "if_cursors": {SOURCE: version}}
        raw = b"\n".join(json.dumps(x).encode() for x in (head, visit(f"writer {n}")))
        try:
            with env.pool.connection() as conn:
                out[n] = ingest.append_batch(conn, env.ctx.blobs, device, ingest.sha256_hex(raw), raw, 1 << 20)["status"]
        except ingest.BookmarkChanged as e:
            out[n] = e.sources
    threads = [threading.Thread(target=put, args=(n,)) for n in (1, 2, 3)]
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        for t in threads:
            t.start()
        until = time.monotonic() + 20
        while conn.execute("SELECT count(*) AS n FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND database ="
                           " (SELECT oid FROM pg_database WHERE datname = current_database())").fetchone()["n"] < 3:
            assert time.monotonic() < until, out
            time.sleep(0.01)
    for t in threads:
        t.join(20)
    (won,) = [n for n, got in out.items() if got == "stored"]
    assert sorted(map(str, out.values())) == sorted([str([SOURCE])] * 2 + ["stored"])
    assert positions(env) == {"history": won} and items(env) == {("browser.history", f"writer {won}"): [f"writer {won}"]}


def test_two_streams_of_one_token_interleave(env, owner, tmp_path):
    born = "2026-01-01"
    f = library(tmp_path / "f", born, "a1", marks=("m1",))
    start(owner, env.w, f)
    collect(env.w, f, stream="bookmarks")
    sql(f, *(f"INSERT INTO {s} (t, title) VALUES ({T + 60_000}, '{s} 2')" for s in ("history", "bookmarks")))
    batches = env.scalar("SELECT count(*) FROM batches")
    assert counts(collect(overtaken(env, lambda: collect(env.w, f, stream="bookmarks")), f)) == (1, 0, 0)
    assert positions(env) == {"history": 2, "bookmarks": 2} and env.scalar("SELECT count(*) FROM batches") == batches + 2
    assert items(env) == {item(born, 1): ["a1"], item(born, 2): ["history 2"], item(born, 1, "bookmarks"): ["m1"], item(born, 2, "bookmarks"): ["bookmarks 2"]}


def test_a_new_stream_is_not_admitted_on_a_proof_that_is_gone(env, owner, tmp_path):
    f = library(tmp_path / "f", "2026-01-01", "a1", marks=("m1",))
    start(owner, env.w, f)
    before = items(env)
    with pytest.raises(Pending, match="书签里没有这条流") as e:
        collect(overtaken(env, lambda: clear(env.w)), f, stream="bookmarks")
    assert e.value.ask[2] == "new-stream" and items(env) == before and entry(env, SOURCE)["cursor"] is None

    start(owner, env.w, f)                                                         # the proof stands: the other stream's progress is merged
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    assert counts(collect(overtaken(env, lambda: collect(env.w, f)), f, stream="bookmarks")) == (1, 0, 0)
    assert positions(env) == {"history": 2, "bookmarks": 1}


def test_a_protected_stream_is_not_replaced_without_a_condition(env, owner, tmp_path):
    """An older client with an old copy of the bookmark, in a batch that also carries a record and another source."""
    f = library(tmp_path / "f", "2026-01-01", "a1")
    start(owner, env.w, f)
    old = bookmark(env, SOURCE)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    collect(env.w, f)
    before, legacy = held(env), {**visit("legacy", b"with the refused batch"), "source": "mac:legacy"}
    data = {legacy["blobs"][0]["sha256"]: (b"with the refused batch", "text/plain")}
    for given in (old, None, {}, {"tasks": {"id": 1}}):
        with pytest.raises(UploadError) as e:
            env.w.upload([legacy], data, cursors={SOURCE: given, "mac:legacy": {"tasks": {"id": 1}}})
        assert (e.value.status, e.value.body) == (409, {"error": "bookmark_protected", "sources": [SOURCE]})
        assert held(env) == before and entry(env, "mac:legacy") is None
    for n in (5, 3):                                                               # a source that never asked for it: as before
        env.w.upload([], cursors={"mac:legacy": {"tasks": {"id": n}}})
    env.w.upload([], cursors={SOURCE: {**bookmark(env, SOURCE), "tasks": {"id": 1}}})
    assert bookmark(env, "mac:legacy") == {"tasks": {"id": 3}} and positions(env) == {"history": 2, "tasks": 1}
    clear(env.w)                                                                   # on purpose
    assert entry(env, SOURCE)["cursor"] is None and counts(start(owner, env.w, f)) == (0, 2, 0)


@pytest.mark.parametrize("folder, status, error", [("INBOX", 409, "bookmark_protected"), (ingest.CONFIRMED, 422, "bad_batch")])
def test_the_mail_collector_stores_nothing_behind_a_refused_bookmark(env, owner, folder, status, error):
    """A collector from before the protection. The mail was sent again without the bookmark, and stored."""
    first, boxes = LATER.replace(b"later", b"first"), {}
    assert sync_mailbox(FakeImap({1: first}), env.w, SHARED, "INBOX", boxes) == 1
    if status == 409:
        opened(owner, env.w, "inbound", source=SHARED).save([], {"id": 1})
    before, was, imap = held(env, SHARED), json.dumps(boxes), FakeImap({1: first, 2: LATER})
    with pytest.raises(UploadError) as e:
        sync_mailbox(imap, env.w, SHARED, folder, boxes)
    assert (e.value.status, e.value.body["error"]) == (status, error) and json.dumps(boxes) == was
    after = held(env, SHARED)
    if status == 409:
        assert after == before
    else:                                                                          # the file went ahead of its batch; no record uses it (sweep_unused)
        assert after[:3] == before[:3] and set(after[3]) - set(before[3]) <= {hashlib.sha256(LATER).hexdigest()}

    if status == 409:                                                              # the protection ends on purpose
        env.w.upload([], cursors={SHARED: {"mailboxes": boxes}}, if_cursors={SHARED: bookmark_version(env.w.exchange([SHARED]), SHARED)})
    name = "INBOX" if status == 409 else "Confirmed"                               # or the folder gets another name
    assert sync_mailbox(imap, env.w, SHARED, name, boxes) == 1
    assert len(rows(env, SHARED)) == 2 and bookmark(env, SHARED) == {"mailboxes": boxes} and boxes[name] == {"uidvalidity": 7, "last_uid": 2}


def test_the_collector_may_change_nested_state_in_place(env, owner, tmp_path):
    start(owner, env.w, library(tmp_path / "f", "2026-01-01", "a1"))
    again = lambda: open_stream(env.w, SOURCE, "history", Found("account-1", "2026-01-01", lambda _: True), DAY)
    s = again()
    s.save([], {"id": 1, "stuck": {"7": "not ready"}})
    s = again()
    s.state["stuck"].pop("7")
    s.save([], s.state)
    assert bookmark(env, SOURCE)["history"]["stuck"] == {}


def test_one_stream_written_twice_at_once(env, owner, tmp_path):
    born = "2026-01-01"
    f = library(tmp_path / "f", born, "a1")
    start(owner, env.w, f)
    copy = library(tmp_path / "copy", born, "a1", "from the copy")
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    with pytest.raises(Pending, match="别的进程"):
        collect(overtaken(env, lambda: collect(env.w, f)), copy)
    assert positions(env) == {"history": 2} and items(env) == {item(born, 1): ["a1"], item(born, 2): ["a2"]}


@pytest.mark.parametrize("theirs", [{"id": True}, {"id": 1.0}, {"id": 1, "seen": [True]}, {"id": 1, "seen": None}], ids=["true", "1.0", "nested", "null"])
def test_a_change_of_type_is_a_change(env, owner, tmp_path, theirs):
    start(owner, env.w, library(tmp_path / "f", "2026-01-01", "a1"))
    s = open_stream(env.w, SOURCE, "history", Found("account-1", "2026-01-01", lambda _: True), DAY)
    s.save([], {"id": 1, "seen": [1]} if "seen" in theirs else {"id": 1})
    asked = env.w.exchange([SOURCE])
    ours = {k: v for k, v in asked["sources"][SOURCE]["cursor"]["history"].items() if k not in ("id", "seen")}
    env.w.upload([], cursors={SOURCE: {"history": {**ours, **theirs}}}, if_cursors={SOURCE: bookmark_version(asked, SOURCE)})
    assert bookmark_version(env.w.exchange([SOURCE]), SOURCE) != bookmark_version(asked, SOURCE)
    before = json.dumps(held(env), default=str)
    with pytest.raises(Pending, match="别的进程"):
        s.save([{k: v for k, v in visit(s.ext_id(2)).items() if k != "blobs"}], {"id": 2})
    assert json.dumps(held(env), default=str) == before


def test_its_own_numbers_are_not_another_writer(env, owner, tmp_path):
    """What jsonb gives back is what the stream expects at the next save, also for a number it writes another way."""
    start(owner, env.w, library(tmp_path / "f", "2026-01-01", "a1"))
    s = open_stream(env.w, SOURCE, "history", Found("account-1", "2026-01-01", lambda _: True), DAY)
    for n in (1, 2):
        s.save([], {"id": n, "x": [1e16, -1.5e+300, -0.0, 1.0, 1e-05, 5e-324, 0.1, 12, True, None]})
    assert json.dumps(bookmark(env, SOURCE)["history"]["x"]) == f"[10000000000000000, -15{'0' * 299}, 0.0, 1.0, 1e-05, 5e-324, 0.1, 12, true, null]"


def test_a_failed_transaction_can_be_repeated(env, monkeypatch):
    env.w.upload([visit("first")], cursors={SOURCE: {"history": {"id": 1}}})
    before, version = held(env), bookmark_version(env.w.exchange([SOURCE]), SOURCE)
    raw = b"\n".join(json.dumps(x).encode() for x in ({"local_helper_batch": 2, "created_ms": T, "cursors": {SOURCE: {"history": {"id": 2}}},
                                                       "if_cursors": {SOURCE: version}}, visit("second")))

    def broken(*_a) -> str:
        raise OSError("the disk is full")
    with monkeypatch.context() as m:
        m.setattr(ingest, "_seal", broken)                                         # the last step: records and bookmark are already written
        with pytest.raises(UploadError) as e:
            env.w.put_batch(raw)
    assert e.value.status == 500 and held(env) == before and bookmark_version(env.w.exchange([SOURCE]), SOURCE) == version
    assert env.w.put_batch(raw)["status"] == "stored" and positions(env) == {"history": 2}
    env.w.upload([], cursors={SOURCE: {"history": {"id": 3}}})
    assert env.w.put_batch(raw)["status"] == "duplicate" and positions(env) == {"history": 3}


def test_the_condition_does_not_replace_the_permission(env, owner, tmp_path):
    f = library(tmp_path / "f", "2026-01-01", "a1")
    start(owner, env.w, f)
    version, before, me = bookmark_version(env.w.exchange([SOURCE]), SOURCE), held(env), collector(env)
    decide(env, SOURCE, ACCESS, me, REVOKE)
    assert env.w.exchange([SOURCE, OTHER])["if_cursors"] == {OTHER: "new"}
    for given in (version, "guess"):                                               # the same answer, whether or not the condition holds
        with pytest.raises(UploadError) as e:
            env.w.upload([], cursors={SOURCE: {}}, if_cursors={SOURCE: given})
        assert (e.value.status, e.value.body["error"]) == (403, "not_authorized")
    with pytest.raises(UploadError) as e:
        collect(env.w, f)
    assert e.value.status == 403 and held(env) == before
    decide(env, SOURCE, ACCESS, me, ALLOW)
    sql(f, f"INSERT INTO history (t, title) VALUES ({T + 60_000}, 'a2')")
    assert counts(collect(env.w, f)) == (1, 0, 0) and positions(env) == {"history": 2}


def test_a_token_cannot_write_the_owners_answer(env, owner, tmp_path):
    f, second = library(tmp_path / "f", "2026-01-01", "a1"), another_device(env)
    start(owner, env.w, f)
    with pytest.raises(Pending) as e:
        collect(second, f)
    forged = {SOURCE: {"history": {**bookmark(env, SOURCE)["history"], ingest.CONFIRMED: {"device": e.value.ask[3]}}}}
    before = held(env)
    with pytest.raises(UploadError) as refused:
        second.upload([], cursors=forged)
    assert refused.value.status == 422 and held(env) == before
    owner(*e.value.ask)
    assert bookmark(env, SOURCE) == forged[SOURCE] and counts(collect(second, f)) == (0, 0, 0)
    assert ingest.CONFIRMED not in bookmark(env, SOURCE)["history"]
