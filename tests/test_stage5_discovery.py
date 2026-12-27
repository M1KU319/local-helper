"""An ordinary client sees the host's actual schemas, without a conversation, model or Agent."""
import hashlib
import json
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import jsonschema

from test_errand_form import browser  # noqa: F401
from test_stage5_browser import task  # noqa: F401
from test_stage5_mail import NAMES
from test_stage5_mail_gmail import ADDRESS, Service
from local_helper import auth, browser_tools, execution, mail_tools, tool_api
from local_helper.gmail import Gmail
from local_helper.tool_client import Client


EXPECTED = {
    "reminders": "list create move rename cancel skip",
    "memory": "list write forget",
    "records": "sources list search read",
    "calendar": "events", "jobs": "status", "sync": "status", "files": "read", "time": "convert",
    "browser": "open observe more fill click pause",
    "mail": "accounts search read thread attachments attachment",
}


def test_inventory_and_contracts_at_caller(env, task, request):  # noqa: F811
    host, *_ = task()
    service = Service()
    mailbox = mail_tools.Account("test", host.device_id, NAMES, gmail=Gmail(ADDRESS, service, service.http))
    adapters = [*browser_tools.tools(host), *mail_tools.tools(env.ctx.blobs, lambda: [mailbox])]
    app = FastAPI()
    tool_api.install(app, env.pool, env.http.app.state.settings, env.ctx.blobs, adapters)
    expected = {f"{namespace}.{name}" for namespace, names in EXPECTED.items() for name in names.split()}
    with env.pool.connection() as conn:
        token = auth.create_token(conn, host.device_id, ["tools:read", "tools:write"])
        execution.grant(conn, token, tools=expected)
    with TestClient(app) as http:
        c = Client("", token, http=http)
        inventory = c.list_tools()
        assert {t["name"] for t in inventory} == expected and len(inventory) == len(expected)
        fingerprints = {}
        for tool in inventory:
            name = tool["name"]
            desc = c.describe_tool(name)
            assert all(desc[k] == v for k, v in tool.items())
            assert desc["evidence"] and set(desc["evidence"]) <= desc["output"]["properties"].keys()
            assert desc["scope"] in ("read", "write") and desc["errors"]["invalid_schema"]
            for side in ("input", "output"):
                jsonschema.Draft202012Validator.check_schema(desc[side])
                assert desc[side]["additionalProperties"] is False
            invalid = c.call(name, {"grant": "approved"})
            assert invalid.code == "invalid_schema" and invalid.data is None
            if desc["input"].get("required"):
                missing = c.call(name, {})
                assert missing.code == "invalid_schema"
            fingerprints[name] = hashlib.sha256(json.dumps(desc, sort_keys=True).encode()).hexdigest()
    assert env.scalar("SELECT count(*) FROM chat_turns") == env.embedder.texts_embedded == 0
    request.node.user_properties.append(("tool_contracts", json.dumps(fingerprints, sort_keys=True)))


def test_public_import_needs_no_agent_or_inference():
    subprocess.run([sys.executable, "-B", "-c", """
import sys
for dep in ("agent", "runtime", "reference", "gateway", "secretary.server", "inference"):
    sys.modules["local_helper." + dep] = None
from local_helper.tool_client import Client
from local_helper.execution import Kernel
"""], check=True, timeout=20)
