"""Compare actual caller contracts at the local HTTP boundary and the optional Agent host."""
import hashlib
import json
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import jsonschema
import pytest

from conftest import email_record, make_eml
from test_errand_form import browser  # noqa: F401
from test_stage5_browser import task  # noqa: F401
from local_helper import auth, local_tools, mail_tools, operations, tool_api
from local_helper.contracts import Conflict
from local_helper.tool_client import Client


def names(**groups):
    return frozenset(f"{prefix}.{suffix}" for prefix, group in groups.items() for suffix in group.split())


LOCAL = names(reminders="list create move rename cancel skip", memory="list write forget",
              records="sources list search read", calendar="events", jobs="status", sync="status", files="read")
MAIL = names(mail="accounts search read thread attachments attachment")
GMAIL = names(gmail="accounts search read thread attachments attachment")
OPTIONAL = GMAIL | names(browser="open observe more fill click pause", time="convert")


def contracts(client, expected):
    inventory = client.list_tools()
    assert {t["name"] for t in inventory} == expected and len(inventory) == len(expected)
    fingerprints = {}
    for tool in inventory:
        name = tool["name"]
        desc = client.describe_tool(name)
        assert all(desc[k] == v for k, v in tool.items())
        assert desc["evidence"] and set(desc["evidence"]) <= desc["output"]["properties"].keys()
        assert desc["scope"] in ("read", "write") and desc["errors"]["invalid_schema"]
        for side in ("input", "output"):
            jsonschema.Draft202012Validator.check_schema(desc[side])
            assert desc[side]["additionalProperties"] is False
        invalid = client.call(name, {"grant": "approved"})
        assert invalid.state == "failed" and invalid.code == "invalid_schema" and invalid.data is None
        if desc["input"].get("required"):
            missing = client.call(name, {})
            assert missing.state == "failed" and missing.code == "invalid_schema" and missing.data is None
        fingerprints[name] = hashlib.sha256(json.dumps(desc, sort_keys=True).encode()).hexdigest()
    return fingerprints


def grant_all(env, device):
    # Even a token that names both sets cannot install a tool or cross the host boundary.
    with env.pool.connection() as conn:
        token = auth.create_token(conn, device, ["tools:read", "tools:write"])
        operations.grant(conn, token, tools=LOCAL | MAIL | OPTIONAL, local_only=False)
    return token


def unavailable(client, names):
    for name in sorted(names):
        with pytest.raises(Conflict, match="tool_unavailable"):
            client.describe_tool(name)
        refused = client.call(name, {})
        assert refused.state == "failed" and refused.code == "tool_unavailable"
        assert client.status(refused.operation_id).code == "not_found"


@pytest.mark.parametrize("configured", [False, True], ids=["local", "with-synced-mail"])
def test_inventory_and_contracts_at_caller(env, request, configured):
    with env.pool.connection() as conn:
        device = auth.create_device(conn, "合成本地目录", "server")
    token = grant_all(env, device)
    mail, blobs = email_record(env.w, make_eml("样品", "合成收件单"))
    env.w.upload([mail], blobs)
    collector = env.scalar("SELECT device_id FROM sources WHERE source_id=%s", mail["source"])
    box = mail_tools.Account("box", device, MAIL, mail["source"], collector)
    app = FastAPI()
    options = {"accounts": lambda: (box,)} if configured else {}
    tool_api.install(app, local_tools.LocalData(env.pool, env.http.app.state.settings, env.ctx.blobs, **options))
    expected = LOCAL | MAIL if configured else LOCAL
    with TestClient(app) as http:
        c = Client("", token, http=http)
        fingerprints = contracts(c, expected)
        assert all(tool["effect"] in {"read", "local"} for tool in c.list_tools())
        unavailable(c, OPTIONAL | (MAIL - expected))
        if configured:
            accounts = c.call("mail.accounts", {})
            assert accounts.data["accounts"] == [dict(id="box", provider="local", restricted=True)]
    assert env.scalar("SELECT count(*) FROM chat_turns") == env.embedder.texts_embedded == 0
    request.node.user_properties.append(("tool_contracts", json.dumps(fingerprints, sort_keys=True)))


def optional_host(env, session):
    from local_helper.agent_tools import browser as browser_adapter, remote_mail, timezone
    from local_helper.agent_tools.gmail import Gmail
    from local_helper.agent_tools.host import Host
    from test_stage5_mail_gmail import ADDRESS, Service

    sdk = Service()
    box = remote_mail.Account("box", session.device_id, GMAIL, gmail=Gmail(ADDRESS, sdk, sdk.http))
    tools = [*browser_adapter.tools(session), *remote_mail.tools(lambda: (box,)), *timezone.tools()]
    token = grant_all(env, session.device_id)
    client = Host(env.pool, tools, guard=local_tools.guard).client(token)
    return client, token, box, sdk


def test_optional_agent_contracts_use_a_separate_host(env, task, request):  # noqa: F811
    session, *_ = task()
    client, _, _, sdk = optional_host(env, session)
    fingerprints = contracts(client, OPTIONAL)
    unavailable(client, LOCAL | MAIL)
    assert client.call("gmail.accounts", {}).data["accounts"] == [
        dict(id="box", provider="gmail", restricted=True)]
    assert not sdk.calls
    assert env.scalar("SELECT count(*) FROM chat_turns") == env.embedder.texts_embedded == 0
    request.node.user_properties.append(("agent_tool_contracts", json.dumps(fingerprints, sort_keys=True)))


def test_local_disclosure_still_protects_the_shared_grant(env, task):  # noqa: F811
    """Browser actions use the simulated driver only. The SDK receives no real request."""
    from test_stage5_browser import CITY, URL, actions

    session, _, ledger, _ = task()
    external, token, box, sdk = optional_host(env, session)
    opened = external.call("browser.open", {"url": URL})
    assert opened.state == "confirmed"
    version = opened.data["version"]
    page = external.call("browser.observe", {}).data
    assert page["version"] == version and page["source"] == "untrusted_page"
    assert "home" in page["text"] and page["controls"][1]["ref"] == "e2"
    session.bind(version, {"e2": "entry"})
    filled = external.call("browser.fill", dict(CITY, version=version))
    assert filled.state == "confirmed" and filled.data["readback_match"] is True
    assert actions(session) == [["open", URL], ["fill", "e2", "青岛"]]
    assert any(event["kind"] == "errand.step" for event in ledger)

    name, args = "gmail.read", dict(account=box.id, id="one")
    pending = external.call(name, args)
    assert (pending.state, pending.code, sdk.calls) == ("waiting", "approval_required", [])
    with env.pool.connection() as conn:
        operations.approve(conn, token, pending.operation_id, name, args, box.binding(name))

    app = FastAPI()
    tool_api.install(app, local_tools.LocalData(env.pool, env.http.app.state.settings, env.ctx.blobs))
    with TestClient(app) as http:
        local = Client("", token, http=http)
        assert local.call(name, args).code == "tool_unavailable"
        saved = local.call("memory.write", dict(kind="fact", line="本地测试批次"))
        assert saved.state == "confirmed"
        fact, = local.call("memory.list", dict(ids=[saved.data["id"]])).data["items"]
        assert fact["line"] == "本地测试批次" and fact["version"] == saved.data["version"]
    assert external.call(name, args, pending.operation_id).code == "local_only"
    assert external.call("browser.open", {"url": URL}).code == "local_only"
    assert actions(session) == [["open", URL], ["fill", "e2", "青岛"]] and not sdk.calls


def test_public_import_needs_no_agent_or_inference():
    subprocess.run([sys.executable, "-B", "-c", """
import sys
for dep in ("agent", "runtime", "reference", "gateway", "secretary.server", "inference",
            "agent_tools", "browser_tools", "gmail"):
    sys.modules["local_helper." + dep] = None
from local_helper.tool_client import Client
from local_helper.local_tools import LocalData
"""], check=True, timeout=20)
