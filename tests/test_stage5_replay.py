"""Independent replay through the public Python client. All grants are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import uuid4

import pytest
from stage5_service import Booking, Offer, Venue, binding

from local_helper import auth
from local_helper.contracts import Conflict
from local_helper.agent_tools.host import Host
from local_helper.operations import approve, grant
from local_helper.tool_schema import Binding, Verified

ORDER = dict(hall="loft", version="spring", seats=2)
FIRST, OTHER, QUOTE = "venue.alpha", "venue.beta", "venue.quote"


def register(env, venue, providers=("alpha", "beta")):
    return Host(env.pool, venue.tools(*providers))


def issue(env, tools=(FIRST, OTHER, QUOTE), *, scopes=("read", "write"), targets=None, local_only=False, device=None):
    with env.pool.connection() as conn:
        device = device or auth.create_device(conn, "Simulated desk", "server")
        token = auth.create_token(conn, device, list(scopes))
        grant(conn, token, tools=tools, targets=targets, local_only=local_only)
    return device, token


def review(env, token, key, name=FIRST, args=ORDER, *, bound=None):
    with env.pool.connection() as conn:
        approve(conn, token, key, name, args, bound or binding(Booking(**args)))


def proposed(env, client, token, name=FIRST, args=ORDER):
    r = client.call(name, args)
    assert (r.state, r.code) == ("waiting", "approval_required")
    review(env, token, r.operation_id, name, args)
    return r.operation_id


@pytest.fixture
def venue():
    return Venue()


def test_plain_python_discovers_schema_and_uses_a_replacement_provider(env, venue):
    kernel = register(env, venue, providers=("delta",))
    _, token = issue(env, tools=("venue.delta", QUOTE), targets=["studio"])
    client = kernel.client(token)
    tools = client.list_tools()
    assert {t["name"] for t in tools} == {QUOTE, "venue.delta"}
    read, write = [next(t["name"] for t in tools if t["effect"] == effect) for effect in ("read", "external")]
    desc = client.describe_tool(write)
    assert desc["scope"] == "write"
    assert set(desc["input"]["required"]) == {"hall", "version", "seats"}
    assert set(desc["output"]["required"]) == {"hall", "provider", "reserved"}
    assert "stale_offer" in desc["errors"] and "reserved" in desc["evidence"]
    assert client.call(read, {"hall": "loft"}).code == "scope_denied"
    first = client.call(read, {"hall": "studio"})
    assert first.state == "confirmed" and first.data == dict(hall="studio", version="fall", capacity=4)
    args = dict(hall=first.data["hall"], version=first.data["version"], seats=3)
    key = proposed(env, client, token, write, args)
    assert not venue.requests and not venue.effects
    receipt = client.call(write, args, key)
    assert receipt.state == "confirmed" and "dispatched_at" in receipt.evidence
    assert receipt.data == dict(hall="studio", reserved=3, provider="delta")
    assert venue.requests == [("delta", key, args)] and len(venue.effects) == 1
    assert client.result(key).state == "confirmed" and len(venue.effects) == 1
    assert env.scalar("SELECT count(*) FROM records") == 0 and env.embedder.texts_embedded == 0


@pytest.mark.parametrize("same_device", [False, True])
def test_token_not_device_owns_the_request(env, venue, same_device):
    kernel = register(env, venue)
    device, token = issue(env)
    _, other = issue(env, device=device if same_device else None)
    a, b = kernel.client(token), kernel.client(other)
    pending = a.call(FIRST, ORDER)
    key = pending.operation_id
    assert pending.state == "waiting"
    for name, args, bound, who in (
        (FIRST, ORDER, None, other),
        (OTHER, ORDER, None, token),
        (FIRST, {**ORDER, "seats": 4}, None, token),
        (FIRST, ORDER, Binding("loft", "book", "obsolete"), token),
        (FIRST, ORDER, Binding("studio", "book", "spring"), token),
        (FIRST, ORDER, Binding("loft", "release", "spring"), token),
    ):
        with pytest.raises(Conflict, match="approval_mismatch"):
            review(env, who, key, name, args, bound=bound)
    assert a.call(FIRST, ORDER, key).state == "waiting"
    assert all(op(key).code == "not_found" for op in (b.result, b.status, b.cancel))
    assert b.call(FIRST, ORDER, key).code == "not_found"
    review(env, token, key)
    assert a.call(OTHER, ORDER, key).code == "operation_conflict"
    assert a.call(FIRST, {**ORDER, "seats": 3}, key).code == "operation_conflict"
    assert not venue.requests
    assert a.call(FIRST, ORDER, key).state == "confirmed"
    assert b.result(key).code == "not_found"
    assert a.call(FIRST, ORDER, key).replayed
    assert venue.requests == [("alpha", key, ORDER)]


def test_restricted_read_after_approval_stops_disclosure_across_clients(env, venue):
    _, token = issue(env)
    first = register(env, venue).client(token)
    key = proposed(env, first, token)
    second = register(env, venue).client(token)
    assert second.call(QUOTE, {"hall": "staff"}).data["version"] == "summer"
    assert first.call(FIRST, ORDER, key).code == "local_only"
    assert second.call(OTHER, ORDER).code == "local_only"
    assert first.call(QUOTE, {"hall": "loft"}).state == "confirmed"
    assert not venue.requests


@pytest.mark.parametrize("alter,code", [
    ("cancel", "cancelled"), ("device", "revoked"), ("grant", "grant_changed"), ("protected", "local_only"),
])
def test_last_check_before_dispatch(env, venue, alter, code):
    device, token = issue(env)
    client = register(env, venue).client(token)
    key = proposed(env, client, token)
    other = register(env, venue).client(token)
    entered, release = Event(), Event()

    def pause():
        entered.set()
        assert release.wait(10)

    venue.before = pause
    with ThreadPoolExecutor(1) as threads:
        worker = threads.submit(client.call, FIRST, ORDER, key)
        try:
            assert entered.wait(5)
            assert other.call(FIRST, ORDER, key).state == "running"
            if alter == "cancel":
                assert other.cancel(key).state == "cancelled"
            elif alter == "protected":
                assert other.call(QUOTE, {"hall": "staff"}).state == "confirmed"
            else:
                with env.pool.connection() as conn:
                    if alter == "device":
                        auth.revoke_device(conn, device)
                    else:
                        grant(conn, token, tools=[FIRST], targets=["studio"], local_only=False)
        finally:
            release.set()
        receipt = worker.result(5)
    assert receipt.code == code and not venue.requests and not venue.effects
    assert other.call(FIRST, ORDER, key).code == code


def test_two_devices_reach_the_same_effect_together(env, venue):
    rendezvous = Barrier(2, timeout=5)
    workers = []
    for name in (FIRST, OTHER):
        _, token = issue(env)
        client = register(env, venue).client(token)
        workers.append((client, name, proposed(env, client, token, name)))
    venue.before, venue.mode = rendezvous.wait, "lost"
    with ThreadPoolExecutor(2) as threads:
        results = [threads.submit(c.call, name, ORDER, key) for c, name, key in workers]
    assert sorted((x.result().state, x.result().code) for x in results) == [
        ("failed", "unresolved_effect"), ("unknown", "timeout")]
    assert len(venue.requests) == len(venue.effects) == 1


def test_cancel_cannot_retract_an_already_sent_request(env, venue):
    _, token = issue(env)
    c = register(env, venue).client(token)
    key = proposed(env, c, token)
    sent, release = Event(), Event()

    def waiting_for_ack():
        sent.set()
        assert release.wait(10)

    venue.after = waiting_for_ack
    with ThreadPoolExecutor(1) as threads:
        worker = threads.submit(c.call, FIRST, ORDER, key)
        try:
            assert sent.wait(5)
            new = register(env, venue).client(token)
            assert new.cancel(key).state == new.status(key).state == "dispatched"
            assert new.call(FIRST, ORDER, key).state == "dispatched"
            assert new.call(OTHER, ORDER).code == "unresolved_effect"
            assert venue.requests == [("alpha", key, ORDER)]
        finally:
            release.set()
        assert worker.result(5).state == "confirmed"
    assert c.status(key).state == "confirmed" and len(venue.effects) == 1


class WorkerLost(BaseException):
    """Simulate losing the worker before it can store the final outcome."""


@pytest.mark.parametrize("mode,state", [("lost", "unknown"), ("partial", "partial"), ("exit", "dispatched")])
def test_restart_reconciles_only_the_original_provider_receipt(env, venue, mode, state):
    device, token = issue(env)
    c = register(env, venue).client(token)
    key = proposed(env, c, token)
    venue.mode = mode
    if mode == "exit":
        def terminate():
            raise WorkerLost
        venue.after = terminate
        with pytest.raises(WorkerLost):
            c.call(FIRST, ORDER, key)
        venue.after = None
    else:
        r = c.call(FIRST, ORDER, key)
        assert r.state == state
        if mode == "lost":
            assert r.data is None and "credential" not in repr(r)
        else:
            assert r.data["reserved"] == 1

    fresh = register(env, venue)
    original = fresh.client(token)
    _, other = issue(env)
    alt = fresh.client(other)
    assert original.status(key).state == state
    assert original.call(FIRST, ORDER, key).state == state
    assert alt.result(key).code == "not_found"
    venue.offers["loft"] = "winter"
    replacement = {**ORDER, "version": "winter"}
    assert alt.call(OTHER, replacement).code == "unresolved_effect"
    assert alt.call(OTHER, dict(hall="studio", version="fall", seats=1)).state == "waiting"
    venue.visible.add(key)
    proof = original.result(key)
    assert proof.replayed and proof.data == venue.effects[0][1].model_dump()
    assert proof.state == ("partial" if mode == "partial" else "confirmed")
    assert original.status(key).state == proof.state
    assert all(pair == (key, device) for pair in venue.lookups)
    assert alt.call(OTHER, replacement).code == ("unresolved_effect" if mode == "partial" else "approval_required")
    assert venue.requests == [("alpha", key, ORDER)] and len(venue.effects) == 1


def test_host_approval_cannot_freeze_stale_inventory(env, venue):
    _, token = issue(env)
    c = register(env, venue).client(token)
    key = proposed(env, c, token)
    venue.offers["loft"] = "autumn"
    result = c.call(FIRST, ORDER, key)
    assert result.code == "stale_offer" and result.retryable and result.evidence == {"version": "autumn"}
    assert c.call(FIRST, {**ORDER, "version": "autumn"}, key).code == "operation_conflict"
    renewed = c.call(FIRST, {**ORDER, "version": "autumn"}, str(uuid4()))
    assert renewed.code == "approval_required" and not venue.requests


def test_refreshing_a_grant_cannot_clear_disclosed_restrictions(env, venue):
    device, token = issue(env)
    c = register(env, venue).client(token)
    read = c.call(QUOTE, {"hall": "staff"})
    assert read.state == "confirmed" and read.data["version"] == "summer"
    assert c.call(FIRST, ORDER).code == "local_only"
    with env.pool.connection() as conn:
        grant(conn, token, tools=[QUOTE, FIRST, OTHER], local_only=False)
    fresh = register(env, venue)
    same = fresh.client(token)
    assert same.call(QUOTE, {"hall": "studio"}).state == "confirmed"
    after = same.call(OTHER, ORDER)
    if after.state == "waiting":
        # Even a normal trusted booking approval is not permission to release the private read.
        review(env, token, after.operation_id, OTHER)
        after = same.call(OTHER, ORDER, after.operation_id)
    assert (after.state, after.code, venue.requests) == ("failed", "local_only", [])
    _, clean = issue(env, device=device)
    independent = fresh.client(clean)
    key = proposed(env, independent, clean)
    assert independent.call(FIRST, ORDER, key).state == "confirmed"
    assert venue.requests == [("alpha", key, ORDER)]


def test_timeout_and_waiting_cancellation_do_not_dispatch(env, venue):
    _, token = issue(env)
    client = register(env, venue).client(token)
    pending = client.call(FIRST, ORDER)
    assert pending.code == "approval_required"
    assert client.cancel(pending.operation_id).state == "cancelled"
    with pytest.raises(Conflict, match="approval_mismatch"):
        review(env, token, pending.operation_id)
    assert client.call(FIRST, ORDER, pending.operation_id).state == "cancelled"
    key = proposed(env, client, token)
    timeout = client.call(FIRST, ORDER, key, timeout=1e-9)
    assert timeout.state == "failed" and timeout.code == "timeout"
    assert client.call(FIRST, ORDER, key).code == "timeout"
    assert not venue.requests


@pytest.mark.parametrize("failure", ["transport", "wrong_evidence"])
def test_reconciliation_failure_keeps_the_unknown_effect_and_redacts_provider_data(env, venue, failure, monkeypatch):
    _, token = issue(env)
    client = register(env, venue).client(token)
    key = proposed(env, client, token)
    venue.mode = "lost"
    assert client.call(FIRST, ORDER, key).state == "unknown"
    secret = "synthetic-private-reference-117"

    def broken_status(identifier, device):
        if failure == "transport":
            raise TimeoutError(secret)
        # A perfectly valid offer is not a receipt for a booking.
        return Verified(Offer(hall=secret, version="spring", capacity=4))

    monkeypatch.setattr(venue, "reconcile", broken_status)
    again = register(env, venue).client(token)
    for receipt in (again.result(key), again.call(FIRST, ORDER, key)):
        assert receipt.state == "unknown" and receipt.data is None and secret not in repr(receipt)
        assert receipt.evidence["reconciliation"] == "unavailable"
    assert again.status(key).state == "unknown" and again.call(OTHER, ORDER).code == "unresolved_effect"
    assert venue.requests == [("alpha", key, ORDER)]


def test_revocation_during_provider_lookup_is_not_locked_out(env, venue, monkeypatch):
    device, token = issue(env)
    first = register(env, venue).client(token)
    key = proposed(env, first, token)
    venue.mode = "lost"
    assert first.call(FIRST, ORDER, key).state == "unknown"
    entered, release = Event(), Event()

    def late(identifier, owner):
        entered.set()
        assert release.wait(10)
        return venue.receipts[identifier, owner]

    monkeypatch.setattr(venue, "reconcile", late)
    fresh = register(env, venue)
    with ThreadPoolExecutor(1) as threads:
        pending = threads.submit(fresh.client(token).result, key)
        try:
            assert entered.wait(5)
            with env.pool.connection() as conn:
                conn.execute("SET LOCAL lock_timeout = '3s'")
                auth.revoke_device(conn, device)
        finally:
            release.set()
        checked = pending.result(5)
    assert checked.code == "revoked" and checked.data is None
    _, other = issue(env)
    assert fresh.client(other).call(OTHER, ORDER).code == "unresolved_effect"
    assert venue.requests == [("alpha", key, ORDER)]
