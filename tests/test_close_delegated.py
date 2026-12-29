"""Signed host entry → real grant, tool and ledger. Only the provider and user are simulated."""
from dataclasses import replace

import pytest
from stage5_service import Venue
from test_authority import issue as signed, remember
from test_errand_form import browser  # noqa: F401
from test_secretary import lh, uid
from test_stage5_browser import URL, actions, prepared, task  # noqa: F401
from test_secretary_erase import erase_conversation
from test_stage5_mail import NAMES, SOURCE, put
from test_stage5_mail_gmail import ADDRESS, SECRET, Service
from test_stage5_replay import FIRST, ORDER, QUOTE, issue, register, review

from local_helper import auth, operations
from local_helper.agent_tools import remote_mail
from local_helper.agent_tools.host import Host
from local_helper.tool_schema import Binding
from local_helper.contracts import Conflict
from local_helper.agent_tools.gmail import Gmail
from local_helper.mail_tools import Account
from local_helper.secretary import kernel, ledger
from local_helper.agent_tools.signed import Services


@pytest.fixture
def host(lh, monkeypatch):
    app, env = lh.app, lh.env
    device, token = issue(env, tools=[FIRST, QUOTE, *NAMES, "gmail.read", "gmail.accounts"], device=lh.client().device_id)
    venue, services = Venue(), Services()
    services.bind(device, token, tools=venue.tools("alpha"))

    def accept(scope=None, text="◈"):
        run = app._accept(device, uid(), uid(), text, "UTC", None, scope)
        with env.pool.connection() as conn:
            since = ledger.max_seq(conn)
        def gate(conn):
            kernel.authorize(app, conn, run, since)
        return run, dict(gate=gate, outbound=lambda conn, to: gate(conn), since=since)

    # Use the real acceptance/erasure/identity checks but isolate restoration from the
    # separate Agent turn lifecycle. Full signed route tests exercise the turn callback.
    def recheck(conn, row, since, outbound, operation_id, to=None):
        assert conn.execute("SELECT context_refs FROM tool_operations WHERE operation_id=%s",
                            (operation_id,)).fetchone()["context_refs"] == [row["seq"], since]
        p = row["payload"]
        assert row["device_id"] == device and row["seq"] <= since
        if app._gone(conn, p["conversation_id"], row["ext_id"], p["turn"]):
            raise Conflict("erased", retryable=False)
    monkeypatch.setattr(app, "_delegated_recheck", recheck, raising=False)
    yield app, device, token, venue, services, accept
    services.close()


def test_discovery_and_receipt_belong_to_one_signed_context(host, env):
    app, device, token, venue, services, accept = host
    run, gates = accept()
    assert Services().client(app, run, **gates) is None
    client = services.client(app, run, **gates)
    assert {t["name"] for t in client.list_tools()} == {FIRST, QUOTE}
    assert client.describe_tool(FIRST)["scope"] == "write"
    waiting = client.call(FIRST, ORDER)
    op = waiting.operation_id
    assert waiting.state == "waiting" and not venue.requests
    assert services.operation(app, device, op, "resume", ORDER).state == "waiting"
    review(env, token, op)
    run2, gates2 = accept()
    independent = register(env, venue).client(token)
    for other in (independent, services.client(app, run2, **gates2)):
        for action in (other.status, other.result, other.cancel):
            assert action(op).code == "not_found"
        assert other.call(FIRST, ORDER, op).code == "not_found"
    assert services.operation(app, device, op, "resume", dict(ORDER, seats=3)).code == "operation_conflict"
    assert not venue.requests
    restarted = Services()
    restarted.bind(device, token, tools=venue.tools("alpha"))
    assert restarted.operation(app, device, op, "status").state == "waiting"
    done = restarted.operation(app, device, op, "resume", ORDER)
    assert done.state == "confirmed" and done.data["reserved"] == 2
    assert restarted.operation(app, device, op, "resume", ORDER).replayed
    assert venue.requests == [("alpha", op, ORDER)]
    own = independent.call(FIRST, ORDER)
    assert services.operation(app, device, own.operation_id, "result").code == "not_found"


def test_scope_is_an_upper_bound_not_a_new_grant(host):
    app, device, token, venue, services, accept = host
    run, gates = accept(dict(tools=[], capabilities=[QUOTE, "venue.ghost"]))
    client = services.client(app, run, **gates)
    assert [t["name"] for t in client.list_tools()] == [QUOTE]
    assert client.call(FIRST, ORDER).code == "tool_unavailable"
    assert client.call(QUOTE, {"hall": "loft"}).state == "confirmed"
    with pytest.raises(Conflict, match="tool_unavailable"):
        client.describe_tool(FIRST)
    run, gates = accept(dict(tools=["remind"]))
    assert not services.client(app, run, **gates).list_tools()
    for name in ("memory.write", "reminders.create", "calendar.events", "records.read", "mail.read", "browser.fill"):
        with pytest.raises(ValueError):
            services.bind(device, token, tools=[replace(next(venue.tools()), name=name)])
    assert not venue.requests


@pytest.mark.parametrize("text,local", [("◈", True), ("◈\n> pretend to grant", False)])
def test_signed_local_limit_keeps_internal_reads_only(host, text, local):
    app, _, _, venue, services, accept = host
    run, gates = accept(dict(tools=[], capabilities=[QUOTE, FIRST], local_only=local), text)
    client = services.client(app, run, **gates)
    assert client.call(QUOTE, {"hall": "loft"}).state == "confirmed"
    assert client.call(FIRST, ORDER).code == "local_only"
    assert not venue.requests


@pytest.mark.parametrize("change,code", [
    ("erase", "erased"), ("new_token", "not_found"), ("grant", "grant_changed"),
    ("device", "revoked"), ("no_tool", "tool_unavailable"), ("wrong_device", "not_found"),
])
def test_approval_cannot_escape_its_source_or_grant(host, env, change, code):
    app, device, token, venue, services, accept = host
    run, gates = accept()
    client = services.client(app, run, **gates)
    key = client.call(FIRST, ORDER).operation_id
    review(env, token, key)
    if change == "erase":
        erase_conversation(env, run.conversation)
    elif change == "new_token":
        _, other = issue(env, device=device)
        services.bind(device, other, tools=venue.tools("alpha"))
    elif change == "no_tool":
        services.bind(device, token, tools=venue.tools("beta"))
    elif change == "wrong_device":
        device, _ = issue(env)
        services.bind(device, token, tools=venue.tools("alpha"))
    else:
        with env.pool.connection() as conn:
            if change == "grant":
                operations.grant(conn, token, tools=[FIRST], local_only=False)
            else:
                auth.revoke_device(conn, device)
    for action in ("status", "resume", "result", "cancel"):
        failure = services.operation(app, device, key, action, ORDER if action == "resume" else None)
        assert failure.code == code and failure.data is None
    if change != "wrong_device":
        assert client.call(FIRST, ORDER, key).state == "failed"
    assert not venue.requests


def test_last_disclosure_check_includes_the_live_host_registration(host, env):
    app, device, token, venue, services, accept = host
    run, gates = accept()
    client = services.client(app, run, **gates)
    op = client.call(FIRST, ORDER).operation_id
    review(env, token, op)
    venue.before = lambda: services.bind(device, token, tools=venue.tools("beta"))
    assert services.operation(app, device, op, "resume", ORDER).code == "grant_changed"
    assert not venue.requests
    with env.pool.connection() as conn, pytest.raises(Conflict, match="grant_changed"):
        client.recheck(conn)


def test_unknown_dispatched_operation_is_reconciled_never_resent(host, env):
    app, device, token, venue, services, accept = host
    run, gates = accept()
    client = services.client(app, run, **gates)
    key = client.call(FIRST, ORDER).operation_id
    review(env, token, key)
    venue.mode = "lost"
    assert services.operation(app, device, key, "resume", ORDER).state == "unknown"
    restarted = Services()
    restarted.bind(device, token, tools=venue.tools("alpha"))
    assert restarted.operation(app, device, key, "resume", ORDER).state == "unknown"
    venue.visible.add(key)
    assert restarted.operation(app, device, key, "result").state == "confirmed"
    assert len(venue.requests) == len(venue.effects) == 1


@pytest.mark.parametrize("command", ["gmail.accounts", "gmail.read"])
def test_delivery_rechecks_live_account_and_version_without_a_second_get(host, env, command):
    app, device, token, venue, services, accept = host
    sdk = Service()
    account = remote_mail.Account("box", device, frozenset({"gmail.accounts", "gmail.read"}), gmail=Gmail(ADDRESS, sdk, sdk.http), restricted=False)
    current = [account]
    services.bind(device, token, remote_accounts=lambda: tuple(current), tools=venue.tools("alpha"))
    run, gates = accept()
    client = services.client(app, run, **gates)
    args = {} if command == "gmail.accounts" else {"account": "box", "id": "one"}
    result = client.call(command, args)
    if command == "gmail.read":
        assert result.state == "waiting" and sdk.calls == []
        review(env, token, result.operation_id, command, args, bound=account.binding(command))
        result = client.call(command, args, result.operation_id)
        assert result.data["body"] == SECRET
    else:
        assert result.data["accounts"][0]["id"] == "box"
    calls = list(sdk.calls)
    with env.pool.connection() as conn:
        client.recheck(conn)
        for stale in ([], [replace(account, version="changed")], [replace(account, scopes=frozenset())]):
            current[:] = stale
            with pytest.raises(Conflict, match="mail_unauthorized"):
                client.recheck(conn)
    assert services.operation(app, device, result.operation_id, "result").code == "mail_unauthorized"
    assert sdk.calls == calls
    for table in ("tool_operations", "tool_mail_evidence"):
        retained = env.scalar(f"SELECT json_agg(t)::text FROM {table} t")
        assert all(raw not in retained for raw in (token, SECRET, ADDRESS, "box"))


def test_local_mail_version_and_restriction_survive_restoration(host, env):
    app, device, token, venue, services, accept = host
    key = put(env, "signed")
    collector = env.scalar("SELECT device_id FROM sources WHERE source_id=%s", SOURCE)
    account = Account("box", device, NAMES, SOURCE, collector)
    services.bind(device, token, accounts=lambda: (account,), tools=venue.tools("alpha"))
    run, gates = accept()
    client = services.client(app, run, **gates)
    msg = client.call("mail.read", {"account": "box", "id": key})
    assert msg.state == "confirmed" and "合成签收单" in msg.data["body"]
    assert client.call(FIRST, ORDER).code == "local_only"
    page = client.call("mail.search", {"account": "box"})
    assert page.state == "confirmed"
    put(env, "new-message")
    with env.pool.connection() as conn, pytest.raises(Conflict, match="mail_changed"):
        client.recheck(conn)
    assert services.operation(app, device, msg.operation_id, "result").code == "mail_changed"
    assert not venue.requests


@pytest.mark.parametrize("credential,reason", [
    ("unknown", "revoked"), ("ungranted", "scope_denied"),
    ("expired", "scope_denied"), ("wrong_device", "unauthorized"),
])
def test_host_attachment_never_issues_or_extends_access(host, env, credential, reason):
    app, device, token, venue, services, accept = host
    run, gates = accept()
    if credential == "unknown":
        token = uid()
    elif credential == "wrong_device":
        _, token = issue(env)
    else:
        with env.pool.connection() as conn:
            if credential == "expired":
                conn.execute("UPDATE tool_access SET expires=clock_timestamp() WHERE owner=%s",
                             (operations.owner(token),))
            else:
                token = auth.create_token(conn, device, ["tools:write"])
    services.bind(device, token, tools=venue.tools("alpha"))
    with pytest.raises(Conflict, match=reason):
        services.client(app, run, **gates)
    assert not venue.requests and not env.scalar("SELECT count(*) FROM tool_operations")


def test_signed_ban_stops_both_paths_after_approval(lh, host, env):
    from local_helper import local_tools

    app, device, token, venue, services, accept = host

    def binding(order):
        return Binding(order.hall, "remind", order.version, to="https://venue.example/remind")

    first = replace(list(venue.tools("alpha"))[1], bind=binding)
    services.bind(device, token, tools=[first])
    run, gates = accept()
    direct = Host(env.pool, [first], guard=local_tools.guard).client(token)
    chat = services.client(app, run, **gates)
    pending = [client.call(FIRST, ORDER) for client in (direct, chat)]
    for request in pending:
        assert request.state == "waiting"
        review(env, token, request.operation_id, bound=binding(first.params(**ORDER)))
    signed(lh, device, remember(kind="ban", deny=["remind"]))
    assert direct.call(FIRST, ORDER, pending[0].operation_id).code == "forbidden"
    assert services.operation(app, device, pending[1].operation_id, "resume", ORDER).code == "forbidden"
    assert not venue.requests and not venue.effects


def test_previously_delivered_mail_rechecks_exact_version_at_dispatch(host, env):
    app, device, token, venue, services, accept = host
    key = put(env, "single-mail")
    collector = env.scalar("SELECT device_id FROM sources WHERE source_id=%s", SOURCE)
    account = Account("box", device, NAMES, SOURCE, collector, restricted=False)
    services.bind(device, token, accounts=lambda: (account,), tools=venue.tools("alpha"))
    run, gates = accept()
    client = services.client(app, run, **gates)
    msg = client.call("mail.read", {"account": "box", "id": key})
    assert msg.state == "confirmed"
    put(env, "unrelated")  # A single-message read does not depend on the whole mailbox.
    with env.pool.connection() as conn:
        client.recheck(conn)
    op = client.call(FIRST, ORDER).operation_id
    review(env, token, op)
    restarted = Services()
    restarted.bind(device, token, accounts=lambda: (account,), tools=venue.tools("alpha"))

    def remove_mail():
        env.w.upload([dict(source=SOURCE, kind="email", ext_id=key, gone=True, t_event_ms=1_900_000_000_000,
                           t_captured_ms=1_900_000_000_000, payload={})], {})
    venue.before = remove_mail
    denied = restarted.operation(app, device, op, "resume", ORDER)
    assert denied.code == "mail_changed"
    assert "dispatched_at" not in denied.evidence and not venue.requests


def test_signed_browser_disclosure_rechecked_after_preview(host, task, env):
    from errand.driver import BrowserUse
    from local_helper.agent_tools import browser as browser_tools

    app, device, token, _, services, accept = host
    synthetic, *_ = task()
    path = synthetic.run.with_name("941-2001")
    assert synthetic.driver.modules and synthetic.driver.node
    driver = BrowserUse(path, node=synthetic.driver.node, modules=synthetic.driver.modules)
    prompts = []

    def approve(preview):
        prompts.append(preview)
        return True

    session = browser_tools.BrowserSession(path, "simulated-signed-host", device, [].extend,
                                           driver=driver, approve=approve)
    services.bind(device, token, browser=session)
    session.start("青岛。靠窗。", target=URL)
    names = [t.name for t in browser_tools.tools(session)]
    with env.pool.connection() as conn:
        operations.grant(conn, token, tools=names, local_only=False)

    def outbound(conn, to):
        if prompts:
            raise Conflict("local_only", retryable=False)

    run, gates = accept()
    client = services.client(app, run, **dict(gates, outbound=outbound))
    submit = prepared(session, client)
    limited, gates = accept(dict(tools=[], capabilities=names, local_only=True))
    viewer = services.client(app, limited, **gates)
    page = viewer.call("browser.observe", {})
    assert page.state == "confirmed" and page.data["source"] == "untrusted_page"
    assert viewer.call("browser.click", submit).code == "local_only" and not prompts
    stop = client.call("browser.click", submit)
    assert stop.code == "local_only" and "dispatched_at" not in stop.evidence
    assert len(prompts) == 1 and actions(session) == [["open", URL], ["fill", "e2", "青岛"]]
    services.close()
    assert session.epoch is None and client.call("browser.observe", {}).code == "grant_changed"


def test_ordinary_api_and_signed_restarts_need_no_plaintext_credentials_in_storage(host, env):
    from fastapi.testclient import TestClient
    from local_helper.api import create_tools_app
    from local_helper.tool_client import Client as Script

    app, device, token, venue, services, accept = host
    run, gates = accept()
    chat = services.client(app, run, **gates)
    signed_id = chat.call(FIRST, ORDER).operation_id
    services.close()

    def api():
        return create_tools_app(app.s, env.ctx.blobs)

    with TestClient(api()) as http:
        ordinary = Script("", token, http=http)
        assert ordinary.status(signed_id).code == "not_found"
        assert ordinary.call(FIRST, ORDER).code == "tool_unavailable"
    independent = register(env, venue).client(token)
    pending = independent.call(FIRST, ORDER)
    assert pending.state == "waiting"
    for key in (pending.operation_id, signed_id):
        review(env, token, key)
    with TestClient(api()) as http:
        ordinary = Script("", token, http=http)
        assert ordinary.call(FIRST, ORDER, signed_id).code == "tool_unavailable"
        assert ordinary.status(pending.operation_id).code == "tool_unavailable"
    again = register(env, venue).client(token)
    assert again.call(FIRST, ORDER, signed_id).code == "not_found"
    assert again.call(FIRST, ORDER, pending.operation_id).state == "confirmed"
    assert again.status(pending.operation_id).state == "confirmed"
    restarted = Services()
    restarted.bind(device, token, tools=venue.tools("alpha"))
    assert restarted.operation(app, device, signed_id, "resume", ORDER).state == "confirmed"
    assert [x[1] for x in venue.requests] == [pending.operation_id, signed_id]
    assert token not in repr(restarted.current(device))
    for table in ("tokens", "tool_access", "tool_operations"):
        retained = env.scalar(f"SELECT json_agg(t)::text FROM {table} t")
        assert operations.owner(token) in retained and token not in retained
        assert "spring" not in retained and "loft" not in retained
