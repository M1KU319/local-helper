"""The same synthetic grant, tools and ledger, with and without the HTTP boundary."""
from dataclasses import asdict
import io
import json
import sys
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from stage5_service import Venue
from test_stage5_replay import FIRST, ORDER, QUOTE, issue, review

from local_helper import execution, operations, tool_api, tool_client
from local_helper.contracts import Conflict


@pytest.fixture
def channels(env):
    venue = Venue()
    _, token = issue(env, scopes=("tools:read", "tools:write"))
    tools = list(venue.tools("alpha"))
    settings = env.http.app.state.settings
    local = execution.Kernel(env.pool, settings, tools).client(token)
    app = FastAPI()
    tool_api.install(app, env.pool, settings, env.ctx.blobs, tools)
    with TestClient(app) as http:
        remote = tool_client.Client("", token, http=http)
        yield local, remote, venue, token


@pytest.mark.parametrize("timeout", [0, 3600])
def test_timeout_preflight_is_a_decision_not_a_lost_receipt(channels, env, timeout):
    local, remote, venue, _ = channels
    op = str(uuid4())
    args = {"hall": "loft"}
    direct = local.call(QUOTE, args, op, timeout)
    raw = remote.http.post("/v1/tools/call", headers=remote.headers,
                           json=dict(name=QUOTE, args=args, operation_id=op, timeout=timeout))
    assert raw.status_code == 422
    assert direct.state == "failed" and direct.code == "invalid_timeout"
    assert not venue.reads and not env.scalar("SELECT count(*) FROM tool_operations")
    got = remote.call(QUOTE, args, op, timeout)
    assert got == direct, got
    assert raw.json() == asdict(got)
    assert got.retryable and got.operation_id == op
    assert got.evidence["fields"][0]["path"] == ["timeout"] and not got.evidence["dispatched"]
    assert remote.status(op).code == "not_found"
    assert remote.call(QUOTE, args, op, timeout=1800).state == "confirmed"
    assert venue.reads == [args] and local.status(op).state == "confirmed"


@pytest.mark.parametrize("field,value,code", [
    ("timeout", True, "invalid_timeout"), ("timeout", "20", "invalid_timeout"),
    ("timeout", None, "invalid_timeout"), ("name", 1, "invalid_schema"),
    ("args", [], "invalid_schema"), ("args", None, "invalid_schema"),
    ("operation_id", "not-an-id", "invalid_operation_id"), ("operation_id", 4, "invalid_operation_id"),
])
def test_envelope_fields_have_the_same_failure_on_both_sides(channels, env, field, value, code):
    local, remote, venue, _ = channels
    body = dict(name=QUOTE, args={"hall": "loft"}, operation_id=str(uuid4()))
    body[field] = value
    direct = local.call(**body)
    raw = remote.http.post("/v1/tools/call", headers=remote.headers, json=body)
    assert raw.status_code == 422
    assert remote.call(**body) == direct and raw.json() == asdict(direct)
    assert direct.code == code and direct.state == "failed"
    assert direct.evidence["fields"][0]["path"] == [field] and direct.evidence["dispatched"] is False
    assert direct.operation_id == ("" if field == "operation_id" else body["operation_id"])
    assert not env.scalar("SELECT count(*) FROM tool_operations") and not venue.reads


@pytest.mark.parametrize("field", ["operation_id", "name", "args", "grant"])
def test_raw_missing_and_forbidden_fields_never_reach_the_executor(channels, env, field):
    _, remote, venue, _ = channels
    body = dict(name=QUOTE, args={"hall": "loft"}, operation_id=str(uuid4()))
    if field == "grant":
        body[field] = "synthetic-sensitive-value"
    else:
        del body[field]
    raw = remote.http.post("/v1/tools/call", headers=remote.headers, json=body)
    assert raw.status_code == 422 and "synthetic-sensitive-value" not in raw.text
    item = raw.json()
    assert item["state"] == "failed" and item["operation_id"] == body.get("operation_id", "")
    assert item["code"] == ("invalid_operation_id" if field == "operation_id" else "invalid_schema")
    assert item["evidence"]["fields"][0]["path"] == [field] and item["retryable"]
    assert not env.scalar("SELECT count(*) FROM tool_operations") and not venue.reads


@pytest.mark.parametrize("timeout", [0.75, 60, 1800])
def test_valid_deadlines_and_replay(channels, env, timeout):
    local, remote, venue, _ = channels
    for first, second in ((local, remote), (remote, local)):
        key = str(uuid4())
        result = first.call(QUOTE, {"hall": "studio"}, key.upper(), timeout)
        assert result.operation_id == key and result.state == "confirmed"
        assert second.status(key.upper()).state == "confirmed"
        replay = second.call(QUOTE, {"hall": "studio"}, key, timeout)
        assert replay.replayed and replay.state == "confirmed"
    assert len(venue.reads) == env.scalar("SELECT count(*) FROM tool_operations") == 2


@pytest.mark.parametrize("args", [{}, {"hall": 3}])
def test_tool_schema_failure_has_a_stored_operation(channels, env, args):
    local, remote, venue, _ = channels
    for first, second in ((local, remote), (remote, local)):
        key = str(uuid4())
        invalid = first.call(QUOTE, args, key)
        assert invalid.state == "failed" and invalid.code == "invalid_schema"
        assert invalid.evidence["fields"][0]["path"] == ["hall"]
        assert second.status(key).code == "invalid_schema"
        assert second.call(QUOTE, {"hall": "loft"}, key).code == "operation_conflict"
    assert not venue.reads and env.scalar("SELECT count(*) FROM tool_operations") == 2
    assert remote.call(QUOTE, {"hall": "loft"}).state == "confirmed"


@pytest.mark.parametrize("key", [None, "", 12, "a-non-uuid"])
def test_status_result_cancel_require_a_valid_id(channels, env, key):
    local, remote, _, _ = channels
    for action in ("status", "result", "cancel"):
        one, two = (getattr(c, action)(key) for c in (local, remote))
        assert one == two and one.code == "invalid_operation_id" and one.operation_id == ""
    assert not env.scalar("SELECT count(*) FROM tool_operations")


def test_permission_denial_is_not_network_failure(channels, env):
    local, remote, venue, token = channels
    with env.pool.connection() as conn:
        execution.grant(conn, token, tools=[QUOTE])
    key = str(uuid4())
    denied = remote.call(FIRST, ORDER, key)
    assert denied == local.call(FIRST, ORDER, key) and denied.code == "scope_denied" and not denied.retryable
    assert remote.http.post("/v1/tools/describe", headers=remote.headers, json={"name": FIRST}).status_code == 403
    with env.pool.connection() as conn:
        conn.execute("UPDATE tokens SET revoked_at=now() WHERE token_sha256=%s", (operations.owner(token),))
    assert local.call(QUOTE, {}, key) == remote.call(QUOTE, {}, key)
    assert remote.call(QUOTE, {}, key).code == "revoked"
    remote.headers.clear()
    assert remote.http.get("/v1/tools").status_code == 401
    assert remote.call(QUOTE, {}, key).code == "revoked"
    assert not env.scalar("SELECT count(*) FROM tool_operations") and not venue.requests


@pytest.mark.parametrize("failure", ["disconnect", "invalid_json", "missing", "mismatch", "422", "500"])
def test_lost_receipt_never_resubmits_or_assumes_rejection(channels, env, failure, monkeypatch):
    local, remote, venue, token = channels
    pending = remote.call(FIRST, ORDER)
    assert pending.state == "waiting" and not venue.requests
    key = pending.operation_id
    review(env, token, key)
    actual = remote.http.request
    attempts = []

    def deliver_then_lose(*a, **kw):
        result = actual(*a, **kw)
        attempts.append(result.json()["state"])
        if failure == "disconnect":
            raise httpx.ReadError("reply lost")
        if failure == "invalid_json":
            return httpx.Response(200, content=b"{")
        if failure == "missing":
            return httpx.Response(200, json={})
        if failure == "mismatch":
            return httpx.Response(200, json={**result.json(), "operation_id": str(uuid4())})
        return httpx.Response(int(failure), json={"detail": [{"loc": ["body", "timeout"], "type": "greater_than"}]})

    with monkeypatch.context() as patch:
        patch.setattr(remote.http, "request", deliver_then_lose)
        got = remote.call(FIRST, ORDER, key)
    assert got.state == "unknown" and got.code == "transport_error" and not got.retryable
    assert got.operation_id == key and attempts == ["confirmed"]
    assert remote.status(key).state == local.result(key).state == "confirmed"
    assert remote.call(FIRST, ORDER, key).replayed
    assert venue.requests == [("alpha", key, ORDER)] and len(venue.effects) == 1


def test_terminal_preserves_codes_and_ids(channels, monkeypatch, capsys, env):
    local, remote, venue, token = channels
    monkeypatch.setenv("LOCAL_HELPER_TOOL_URL", "http://127.0.0.1")
    monkeypatch.setenv("LOCAL_HELPER_TOOL_TOKEN", token)
    monkeypatch.setattr(tool_client, "Client", lambda url, credential: remote)
    key = str(uuid4())

    def invoke(text, *options):
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        monkeypatch.setattr(sys, "argv", ["tool_client", "call", QUOTE, "--id", key, *options])
        tool_client.main()
        return json.loads(capsys.readouterr().out)

    for timeout in ("0", "3600", "no"):
        failure = invoke('{"hall":"loft"}', "--timeout", timeout)
        assert (failure["operation_id"], failure["state"], failure["code"]) == (key, "failed", "invalid_timeout")
    assert invoke("{")["code"] == "invalid_schema"
    assert not venue.reads and not env.scalar("SELECT count(*) FROM tool_operations")
    done = invoke('{"hall":"loft"}', "--timeout", "1800")
    assert done["state"] == "confirmed" and local.status(key).code == "ok" and len(venue.reads) == 1


def test_invalid_discovery_name_is_the_same_structured_conflict(channels):
    local, remote, _, _ = channels
    for c in (local, remote):
        with pytest.raises(Conflict, match="invalid_schema") as problem:
            c.describe_tool("")
        assert problem.value.result.evidence["fields"][0]["path"] == ["name"]


@pytest.mark.parametrize("payload", [{"timeout": float("inf")}, {"timeout": float("nan")},
                                     {"args": {"hall": object()}}, {"args": {"hall": float("nan")}}])
def test_unserializable_arguments_are_rejected_before_network(channels, env, monkeypatch, payload):
    local, remote, venue, _ = channels
    params = dict(name=QUOTE, args={"hall": "loft"}, operation_id=str(uuid4())) | payload
    monkeypatch.setattr(remote.http, "request", lambda *a, **kw: pytest.fail("invalid request reached HTTP"))
    result = remote.call(**params)
    assert result == local.call(**params) and result.state == "failed" and result.retryable
    assert result.code == ("invalid_timeout" if "timeout" in payload else "invalid_schema")
    assert not venue.reads and not env.scalar("SELECT count(*) FROM tool_operations")


def test_non_operation_errors_never_echo_or_parse_an_unchecked_identifier(channels):
    from local_helper.tool_protocol import rejected

    _, remote, _, _ = channels
    for value in ("invalid-id", 9, ["extra"]):
        body = {"operation_id": value, "name": ""}
        reply = remote.http.post("/v1/tools/describe", headers=remote.headers, json=body)
        assert reply.status_code == 422 and reply.json()["operation_id"] == ""
        error = rejected(body, [{"loc": ("body", "name"), "type": "string_too_short"}])
        assert error.code == "invalid_schema" and error.operation_id == ""
