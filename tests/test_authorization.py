"""Historical permission matrix, upgrade guards and collection-only HTTP boundaries."""
from __future__ import annotations

import ast
import inspect
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import psycopg
import pytest
import testdb
from conftest import note

from local_helper import authorization, auth, cli
from local_helper.authorization import ACCESS, ALLOW, ANALYZE, ANY, COLLECT, DENY, DISCLOSE, HERE, RETAIN, REVOKE, Rules
from local_helper.client import UploadError
from local_helper.ingest import LEDGER_LOCK

pytestmark = pytest.mark.unapproved

NOTES, SCREEN = "mac:manual", "mac:activity"
LAN, CLOUD = testdb.LAN, testdb.CLOUD
NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
PAST, FUTURE = NOW - timedelta(seconds=1), NOW + timedelta(seconds=1)


def decide(env, source: str, activity: str, party: str = HERE, effect: str = ALLOW, expires: datetime | None = None) -> None:
    with env.pool.connection() as conn:
        authorization.decide(conn, source, activity, party, effect, expires)


def keep(env, *sources: str) -> None:
    """Collection and storage, nothing else."""
    for s in sources:
        decide(env, s, COLLECT)
        decide(env, s, RETAIN)


def device(env, client) -> str:
    return env.scalar("SELECT device_id FROM tokens WHERE token_sha256 = %s", sha256(client.headers["Authorization"].removeprefix("Bearer ").encode()).hexdigest())


def standing(env, source: str) -> tuple | None:
    """The bookmark, the count and the times the server keeps for a source, read from the table itself: the answers may withhold them."""
    with env.pool.connection() as conn:
        row = conn.execute("SELECT cursor, record_count, last_received, last_event FROM sources WHERE source_id = %s", (source,)).fetchone()
    return row and tuple(row.values())


def files(env) -> list[str]:
    """Every file under the archive, temporary ones and sealed batches included."""
    root = Path(env.ctx.blobs.root)
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def refused(call) -> list[dict]:
    with pytest.raises(UploadError) as e:
        call()
    assert e.value.status == 403 and e.value.body["error"] == "not_authorized", e.value
    return e.value.body["denied"]


# ───────────── The matrix ─────────────

STATES = {      # decisions for the exact source and party -> the reason, None: allowed
    "none": ({}, "not_authorized"),
    "allow": ({"s": (ALLOW, None)}, None),
    "allow until later": ({"s": (ALLOW, FUTURE)}, None),
    "expired": ({"s": (ALLOW, PAST)}, "expired"),
    "expires now": ({"s": (ALLOW, NOW)}, "expired"),
    "denied": ({"s": (DENY, None)}, "denied"),
    "revoked": ({"s": (REVOKE, None)}, "revoked"),
    "general approval": ({ANY: (ALLOW, None)}, None),
    "general approval, source denied": ({ANY: (ALLOW, None), "s": (DENY, None)}, "denied"),
    "general refusal, source approved": ({ANY: (DENY, None), "s": (ALLOW, None)}, "denied"),
    "general approval, source revoked": ({ANY: (ALLOW, None), "s": (REVOKE, None)}, "revoked"),
    "general approval, source expired": ({ANY: (ALLOW, None), "s": (ALLOW, PAST)}, "expired"),
}
PARTIES = [(COLLECT, HERE), (RETAIN, HERE), (ANALYZE, HERE), (ANALYZE, LAN), (ANALYZE, CLOUD), (ACCESS, "dev_a"), (DISCLOSE, LAN), (DISCLOSE, CLOUD)]


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("activity,party", PARTIES)
def test_each_activity_at_each_destination(activity, party, state):
    given, reason = STATES[state]
    rules = Rules(NOW, {(s, activity, party): d for s, d in given.items()})
    got = rules.refusal("s", activity, party)
    assert (got and got.reason) == reason
    # The same decision says nothing about another activity, another party or another source.
    for other, where in PARTIES:
        if (other, where) != (activity, party):
            assert rules.refusal("s", other, where).reason == "not_authorized", (other, where)
    if ANY not in given:
        assert rules.refusal("t", activity, party).reason == "not_authorized"


@pytest.mark.parametrize("given,allowed", [
    ([], False), ([ANALYZE], False), ([DISCLOSE], False), ([ANALYZE, DISCLOSE], True)])
@pytest.mark.parametrize("party", [LAN, CLOUD])
def test_a_model_elsewhere_needs_both_analysis_and_disclosure(party, given, allowed):
    rules = Rules(NOW, {("s", a, party): (ALLOW, None) for a in given})
    assert (rules.analyzing("s", party) is None) == allowed
    assert rules.analyzing("s", HERE).reason == "not_authorized"          # approval for a remote model is not approval for a local one


def test_a_refusal_for_every_destination_covers_each_one():
    rules = Rules(NOW, {("s", DISCLOSE, ANY): (DENY, None), ("s", DISCLOSE, LAN): (ALLOW, None), ("s", ANALYZE, LAN): (ALLOW, None)})
    assert rules.refusal("s", DISCLOSE, LAN).reason == rules.analyzing("s", LAN).reason == "denied"


@pytest.mark.parametrize("given,reason", [      # access decisions by (source, party) -> why the bookmark is withheld, None: it is not
    ({}, None),                                                             # a collector needs no approval for access
    ({("s", "dev_a"): (ALLOW, None)}, None),
    ({("s", "dev_a"): (ALLOW, FUTURE)}, None),
    ({("s", "dev_a"): (DENY, None)}, "denied"),
    ({("s", "dev_a"): (REVOKE, None)}, "revoked"),
    ({("s", "dev_a"): (ALLOW, PAST)}, "expired"),
    ({("s", ANY): (REVOKE, None)}, "revoked"),
    ({("s", ANY): (ALLOW, PAST)}, "expired"),
    ({(ANY, "dev_a"): (REVOKE, None)}, "revoked"),
    ({(ANY, ANY): (DENY, None)}, "denied"),
    ({(ANY, ANY): (DENY, None), ("s", "dev_a"): (ALLOW, None)}, "denied"),
    ({(ANY, ANY): (ALLOW, None), ("s", "dev_a"): (REVOKE, None)}, "revoked"),
    ({("s", ANY): (REVOKE, None), ("s", "dev_a"): (ALLOW, None)}, None),     # taken from every device, given back to this one
    ({(ANY, ANY): (REVOKE, None)}, None),                                   # names neither: also how a general refusal is lifted
    ({(ANY, ANY): (ALLOW, PAST)}, None),
    ({("s", "dev_b"): (DENY, None), ("t", ANY): (DENY, None)}, None),       # another device, another source
])
def test_when_a_source_is_closed_to_its_collector(given, reason):
    rules = Rules(NOW, {(s, ACCESS, p): d for (s, p), d in given.items()})
    assert [(r.source, r.activity, r.party, r.reason) for r in rules.closed(["s", "s"], "dev_a")] == ([("s", ACCESS, "dev_a", reason)] if reason else [])
    if not given:                                       # not closed is not an approval: reading and delivering are still refused
        assert rules.refusal("s", ACCESS, "dev_a").reason == "not_authorized" and len(rules.storing(["s"])) == 2


def test_what_a_decision_may_say(env):
    with env.pool.connection() as conn:
        for bad in [("s", "publish", HERE, ALLOW), ("s", COLLECT, LAN, ALLOW), ("s", ANALYZE, ANY, ALLOW), ("s", DISCLOSE, ANY, ALLOW), ("s", DISCLOSE, HERE, ALLOW),
                    ("s", ACCESS, "dev_nobody", ALLOW), ("s", ANALYZE, "lan:", ALLOW), ("s", ANALYZE, "192.168.0.1", ALLOW), ("a b", COLLECT, HERE, ALLOW),
                    ("s", COLLECT, HERE, DENY, FUTURE), ("s", COLLECT, HERE, ALLOW, FUTURE.replace(tzinfo=None))]:
            with pytest.raises(ValueError):
                authorization.decide(conn, *bad)
        for retired in [ANALYZE, DISCLOSE]:
            with pytest.raises(ValueError):
                authorization.decide(conn, "s", retired, LAN, ALLOW)
        assert not conn.execute("SELECT 1 FROM permissions UNION ALL SELECT 1 FROM destinations").fetchall()


def test_decisions_are_added_never_changed(env):
    decide(env, NOTES, COLLECT)
    decide(env, NOTES, COLLECT, effect=REVOKE)
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO destinations (endpoint, destination) VALUES ('127.0.0.1:9100', 'lan:model')")
    for table in ("permissions", "destinations"):
        for change in (f"DELETE FROM {table}", f"TRUNCATE {table}", f"UPDATE {table} SET seq = DEFAULT"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"), env.pool.connection() as conn:
                conn.execute(change)
    assert env.scalar("SELECT array_agg(effect ORDER BY seq) FROM permissions") == [ALLOW, REVOKE]


# ───────────── Collection and retention ─────────────

def test_only_the_command_line_records_decisions():
    root = Path(authorization.__file__).parent
    calls = set()
    for p in root.rglob("*.py"):
        for n in ast.walk(ast.parse(p.read_text())):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "authorization" and n.attr in ("decide", "declare"):
                calls.add(p.relative_to(root).as_posix())
        if p.name != "authorization.py":
            assert not re.search(r"INSERT INTO (permissions|destinations)", p.read_text()), p
    assert calls == {"cli.py"}


class Kept:
    """A connection without a database: it keeps the statements of each transaction, and one outside a transaction fails."""

    def __init__(self):
        self.done, self.open = [], None

    @contextmanager
    def transaction(self):
        self.open = []
        yield
        self.done.append(self.open)
        self.open = None

    def execute(self, sql: str, args: tuple = ()) -> None:
        self.open.append((sql, args))


def test_only_a_rehearsal_closes_everything_and_that_opens_nothing():
    """Recovery can only restrict access. Only the owner command may approve anything."""
    root = Path(authorization.__file__).parent
    assert {p.relative_to(root).as_posix() for p in root.rglob("*.py") if "close_all" in p.read_text()} == {"authorization.py", "rehearsal.py"}
    assert list(inspect.signature(authorization.close_all).parameters) == ["conn"]
    assert {p.relative_to(root).as_posix() for p in root.rglob("*.py") if "withdraw_inferred_grants" in p.read_text()} == {"authorization.py", "db.py"}
    assert list(inspect.signature(authorization.withdraw_inferred_grants).parameters) == ["conn"]
    conn = Kept()
    authorization.close_all(conn)
    for lock, insert, notify in conn.done:                                  # each one as decide records it, under the ledger lock
        assert lock == ("SELECT pg_advisory_xact_lock(%s)", (LEDGER_LOCK,)) and insert[0].startswith("INSERT INTO permissions ") and notify[0].startswith("NOTIFY ")
    rows = [insert[1] for _, insert, _ in conn.done]
    assert rows == [("*", "collect", "this-machine", "deny", None), ("*", "retain", "this-machine", "deny", None),
                    ("*", "analyze", "*", "deny", None), ("*", "access", "*", "deny", None), ("*", "disclose", "*", "deny", None)]

    approved = {(s, a, p): (ALLOW, None) for s in ("s", ANY) for a, p in PARTIES}
    lifted = {(ANY, a, HERE if a in (COLLECT, RETAIN) else ANY): (REVOKE, None) for a in authorization.ACTIVITIES}      # an earlier general refusal, withdrawn
    for before in ({}, approved, lifted, {**lifted, **approved}):
        after = Rules(NOW, {**before, **{(s, a, p): (effect, expires) for s, a, p, effect, expires in rows}})
        assert {after.refusal(s, a, p).reason for s in ("s", "named nowhere") for a, p in PARTIES} == {"denied"}
    assert not any(Rules(NOW, approved).refusal(s, a, p) for s in ("s", "named nowhere") for a, p in PARTIES)      # the control: all of it was open


def test_the_upgrade_keeps_collection_storage_and_reading_only(env):
    with testdb.upgrading("036") as (conn, finish):
        conn.execute("INSERT INTO sources (source_id) VALUES ('old:notes'), ('secretary'), ('mac:gateway')")
        for d, scopes, gone in (("dev_reader", ["read"], False), ("dev_writer", ["write"], False), ("dev_tools", ["tools:read"], False), ("dev_gone", ["read"], True)):
            conn.execute("INSERT INTO devices (device_id, name, platform, revoked_at) VALUES (%s, 'x', 'server', CASE WHEN %s THEN now() END)", (d, gone))
            conn.execute("INSERT INTO tokens (token_sha256, device_id, scopes) VALUES (%s, %s, %s)", (sha256(d.encode()).hexdigest(), d, scopes))
        finish()
        got = {(r["source"], r["activity"], r["party"], r["effect"]) for r in conn.execute("SELECT * FROM permissions WHERE source = 'old:notes'")}
        assert got == {("old:notes", COLLECT, HERE, ALLOW), ("old:notes", RETAIN, HERE, ALLOW), ("old:notes", ACCESS, "dev_reader", ALLOW), ("old:notes", ACCESS, "dev_tools", ALLOW)}
        own = {(r["activity"], r["party"]) for r in conn.execute("SELECT * FROM permissions WHERE source IN ('secretary', 'mac:gateway')")}
        assert own == {(ACCESS, "dev_reader"), (ACCESS, "dev_tools")}            # no write token may set a bookmark for them
        assert not conn.execute("SELECT 1 FROM permissions WHERE activity IN ('analyze', 'disclose')").fetchall()

@pytest.mark.parametrize("activity", (COLLECT, RETAIN))
@pytest.mark.parametrize(("effect", "reason"), [(REVOKE, "revoked"), (DENY, "denied")])
def test_revoked_frontier_never_takes_a_new_or_duplicate_batch(env, activity, effect, reason):
    raw = b'{"local_helper_batch":1,"created_ms":12}\n' + b'{"source":"mac:manual","kind":"owner.note","ext_id":"6f9619ff-8b86-4011-b42d-00c04fc964ff","t_event_ms":12,"payload":{"text":"ok"}}'
    assert len(refused(lambda: env.w.put_batch(raw))) == 2
    assert files(env) == [] and standing(env, NOTES) is None
    keep(env, NOTES)
    assert env.w.put_batch(raw)["status"] == "stored"
    before = files(env), standing(env, NOTES)
    decide(env, NOTES, activity, effect=effect)
    for send in [lambda: env.w.put_batch(raw), lambda: env.w.upload([note("blocked", "blocked")])]:
        assert refused(send) == [{"source": NOTES, "activity": activity, "party": HERE, "reason": reason}]
    assert before == (files(env), standing(env, NOTES))


def test_access_is_separate_from_collection_and_retention(env):
    record = note("private", "should not appear")
    keep(env, NOTES)
    env.w.upload([record])
    seq = env.scalar("SELECT max(seq) FROM records")
    reader = device(env, env.r)
    for action in [None, ALLOW, REVOKE]:
        if action is not None:
            decide(env, NOTES, ACCESS, reader, action)
        visible = action == ALLOW
        assert bool(env.r.get("/v1/records")["records"]) == visible
        assert bool(env.r.get("/v1/status")["sources"]) == visible
        assert bool(env.r.get("/v1/coverage")["items"]) == visible
        assert env.http.get(f"/v1/records/{seq}", headers=env.r.headers).status_code == (200 if visible else 404)
        assert env.http.get("/v1/records", headers=env.w.headers).status_code == 403
        assert env.w.exchange([NOTES]) == {"sources": {NOTES: None}, "denied": []}
    with env.pool.connection() as conn:
        auth.revoke_device(conn, reader)
    assert env.http.get("/v1/records", headers=env.r.headers).status_code == 401


def test_restored_permissions_close_reads_and_collection(env):
    keep(env, NOTES)
    decide(env, NOTES, ACCESS, device(env, env.r))
    env.w.upload([note("old", "old")])
    with env.pool.connection() as conn:
        authorization.close_all(conn)
    assert env.r.get("/v1/records") == {"records": []}
    assert {d["activity"] for d in refused(lambda: env.w.upload([note("new", "new")]))} == {COLLECT, RETAIN}
    assert env.scalar("SELECT count(*) FROM records") == 1
