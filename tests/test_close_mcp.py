"""Real MCP transport and loopback API protocols. No service, model, account or browser."""

import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from uuid import UUID, uuid4


def exercise(settings):
    # A fresh process keeps the imports made during pytest fixture setup out of this proof.
    blocked = {"errand", "local_helper.agent", "local_helper.runtime", "local_helper.inference",
               "local_helper.gateway", "local_helper.secretary.server", "local_helper.cloud", "local_helper.reference",
               "local_helper.models", "local_helper.vision", "local_helper.embedder", "local_helper.transcribe",
               "local_helper.agent_tools", "googleapiclient", "local_helper.browser_tools",
               "local_helper.gmail", "imaplib", "smtplib"}
    attempts = []

    class Forbid:
        def find_spec(self, fullname, path, target=None):
            if fullname in blocked:
                attempts.append(fullname)
                raise ModuleNotFoundError(fullname)

    sys.meta_path.insert(0, Forbid())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import anyio
    import jsonschema
    from fastapi.testclient import TestClient
    from mcp.client import Client as MCP
    from mcp.client.stdio import StdioServerParameters
    from local_helper import auth, local_tools, operations
    from local_helper.api import create_tools_app
    from local_helper.config import Settings
    from local_helper.mcp_tools import LocalTools
    from local_helper.tool_client import Client

    app = create_tools_app(Settings(**settings))
    if sys.argv[1:] == ["--tools"]:
        # Exercise the actual stdio command. Substitute only the socket with the same ASGI app.
        from functools import partial
        from local_helper import mcp_server, tool_client

        with TestClient(app) as http:
            tool_client.Client = partial(Client, http=http)
            mcp_server.main()
        assert not attempts and blocked.isdisjoint(sys.modules), attempts
        return

    grant = ["records.search", "memory.list", "memory.write", "reminders.list", "reminders.create"]
    controls = {"operation.status", "operation.result", "operation.cancel", "tool.describe"}

    async def scenario(http):
        with app.state.pool.connection() as conn:
            device = auth.create_device(conn, "isolated MCP", "server")
            token = auth.create_token(conn, device, ["tools:read", "tools:write"])
            reader = auth.create_token(conn, device, ["tools:read"])
            operations.grant(conn, token, tools=["records.search"])
            operations.grant(conn, reader, tools=grant)
        client = Client("", token, http=http)
        async with MCP(LocalTools(client)) as mcp, MCP(LocalTools(Client("", reader, http=http))) as ro:
            async def invoke(name, inputs, *, error=None, peer=mcp):
                result = await peer.call_tool(name, inputs)
                assert result.is_error == (error is not None), result
                body = json.loads(result.content[0].text)
                assert result.structured_content == body
                assert token not in result.content[0].text and reader not in result.content[0].text
                if error:
                    assert body["code"] == error and body["state"] == "failed", body
                return body

            assert {t.name for t in (await mcp.list_tools()).tools} == controls | {"records.search"}
            assert {t.name for t in (await ro.list_tools()).tools} == controls | {"records.search", "memory.list", "reminders.list"}
            op = dict(operation_id=str(uuid4()))
            write = dict(**op, args=dict(kind="fact", line="合成记忆甲"))
            await invoke("memory.write", write, error="scope_denied")
            await invoke("memory.write", write, peer=ro, error="scope_denied")
            excluded = ["browser.open", "gmail.read", "terminal.exec", "filesystem.open", "time.convert", "mail.send"]
            with app.state.pool.connection() as conn:
                operations.grant(conn, token, tools=[*grant, *excluded])
            tools = {t.name: t for t in (await mcp.list_tools()).tools}
            assert set(tools) == controls | set(grant)
            assert all(token not in t.model_dump_json() for t in tools.values())
            for name in grant:
                spec = tools[name]
                full = await invoke("tool.describe", {"name": name})
                assert full == client.describe_tool(name)
                assert full["errors"] and full["evidence"]
                assert spec.annotations.read_only_hint == (full["effect"] == "read")
                assert spec.input_schema["properties"]["args"]["properties"] == full["input"]["properties"]
                assert ("operation_id" in spec.input_schema["required"]) == (full["scope"] == "write")
                for schema in (spec.input_schema, spec.output_schema):
                    jsonschema.Draft202012Validator.check_schema(schema)
            for name in excluded:
                await invoke(name, {"args": {}}, error="tool_unavailable")
            await invoke("tool.describe", {"name": "memory.forget"}, error="scope_denied")
            query = dict(args=dict(source="iphone:notes", kind="note", query={"text": "展板"}))
            jsonschema.validate(query, tools["records.search"].input_schema)
            result = await invoke("records.search", query)
            jsonschema.validate(result, tools["records.search"].output_schema)
            assert str(UUID(result["operation_id"])) == result["operation_id"]
            note, = result["data"]["items"]
            assert note["ext_id"] == "sample-mcp"
            bad = await invoke("memory.write", {"args": write["args"]}, error="invalid_operation_id")
            assert bad["evidence"]["dispatched"] is False
            await invoke("memory.write", dict(write, token=reader), error="invalid_schema")
            invalid = await invoke("memory.write", dict(operation_id=str(uuid4()), args={"kind": "fact"}),
                                   error="invalid_schema")
            assert any(e["path"] == ["line"] for e in invalid["evidence"]["fields"])
            stored = await invoke("memory.write", write)
            assert stored["state"] == "confirmed" and stored["operation_id"] == op["operation_id"]
            assert (await invoke("memory.write", write))["replayed"]
            await invoke("memory.write", dict(write, args=dict(kind="fact", line="篡改")), error="operation_conflict")
            fact, = (await invoke("memory.list", {"args": {}}))["data"]["items"]
            assert fact["line"] == "合成记忆甲" and fact["version"] == stored["data"]["version"]
            assert (await invoke("operation.status", op))["state"] == "confirmed"
            assert (await invoke("operation.result", op))["data"] == stored["data"]
            assert (await invoke("operation.cancel", op))["state"] == "confirmed"
            await invoke("operation.result", op, peer=ro, error="not_found")

            # Reconnect over standard MCP pipes and recover the same authorized operation.
            remote = StdioServerParameters(
                command=sys.executable, args=["-I", "-B", __file__, "--tools"],
                env={"LOCAL_HELPER_TOOL_URL": "http://127.0.0.1:9", "LOCAL_HELPER_TOOL_TOKEN": token,
                     "TEST_ASGI": json.dumps(settings)})
            async with MCP(remote) as pipe:
                assert {t.name for t in (await pipe.list_tools()).tools} == set(tools)
                assert (await invoke("operation.result", op, peer=pipe))["data"] == stored["data"]
                assert (await invoke("memory.write", write, peer=pipe))["replayed"]

            # Pause just before a real local write. A concurrent MCP request must be able to cancel it.
            entered, release = Event(), Event()
            original = local_tools._apply

            def paused(*args):
                entered.set()
                assert release.wait(10)
                return original(*args)

            local_tools._apply = paused
            pending = dict(operation_id=str(uuid4()))

            async def write_reminder():
                args = dict(text="不得写入", schedule=dict(at="2045-10-21T09:00:00", zone="UTC"))
                reply = await invoke("reminders.create", dict(**pending, args=args))
                assert reply["state"] == "cancelled"

            async with anyio.create_task_group() as tg:
                tg.start_soon(write_reminder)
                try:
                    assert await anyio.to_thread.run_sync(entered.wait, 5)
                    assert (await invoke("operation.status", pending))["state"] == "running"
                    assert (await invoke("operation.cancel", pending))["state"] == "cancelled"
                finally:
                    release.set()
            assert not (await invoke("reminders.list", {"args": {}}))["data"]["items"]

            with app.state.pool.connection() as conn:
                auth.revoke_device(conn, device)
            assert not (await mcp.list_tools()).tools
            await invoke("memory.write", dict(write, operation_id=str(uuid4())), error="revoked")
            await invoke("operation.result", op, error="revoked")

    with TestClient(app) as http:
        anyio.run(scenario, http)
    assert not attempts and blocked.isdisjoint(sys.modules), attempts


if __name__ == "__main__":
    exercise(json.loads(os.environ.pop("TEST_ASGI")) if sys.argv[1:] == ["--tools"] else json.load(sys.stdin))
else:
    def test_mcp_role_scoped_local_host(env):
        from conftest import note
        from local_helper.projections import run_all
        from local_helper.projections.registry import REGISTRY

        env.w.upload([note("sample-mcp", "合成展板")])
        run_all(env.pool, env.ctx, [p for p in REGISTRY if p.name == "search"])
        config = {k: getattr(env.http.app.state.settings, k) for k in ("dsn", "blob_dir", "about_me", "habits")}
        subprocess.run([sys.executable, "-I", "-B", __file__], text=True, input=json.dumps(config), check=True, timeout=55)
        assert env.scalar("SELECT count(*) FROM chat_reminders") == 0
        assert env.scalar("SELECT count(*) FROM chat_turns") == env.embedder.texts_embedded == 0

    def test_read_only_default_and_explicit_host(monkeypatch, capsys):
        import anyio
        import pytest
        from mcp.client import Client as MCP
        from local_helper import mcp_server
        from local_helper.mcp_tools import LocalTools

        monkeypatch.setenv("LOCAL_HELPER_URL", "http://127.0.0.1:9")
        monkeypatch.setenv("LOCAL_HELPER_READ_TOKEN", "only-read")
        monkeypatch.setenv("LOCAL_HELPER_TOOL_TOKEN", "tool-only")
        monkeypatch.setenv("LOCAL_HELPER_TOOL_URL", "http://127.0.0.1:9")
        seen = []

        async def inspect(server):
            if isinstance(server, LocalTools):
                assert server.client.headers == {"Authorization": "Bearer tool-only"}
                seen.append("dedicated")
                return
            async with MCP(server) as c:
                tools = (await c.list_tools()).tools
                assert {t.name for t in tools} == {"status", "search", "get_record", "screen_timeline",
                                                    "screen_summaries", "about_me", "my_habits"}
                assert all(t.annotations.read_only_hint for t in tools)
                seen.append("read")

        monkeypatch.setattr(mcp_server.MCPServer, "run", lambda server: anyio.run(inspect, server))
        monkeypatch.setattr(sys, "argv", ["local_helper.mcp_server"])
        mcp_server.main()
        monkeypatch.setattr(sys, "argv", ["local_helper.mcp_server", "--tools"])
        mcp_server.main()
        monkeypatch.setenv("LOCAL_HELPER_TOOL_URL", "https://invalid.example")
        with pytest.raises(SystemExit):
            mcp_server.main()
        monkeypatch.delenv("LOCAL_HELPER_TOOL_TOKEN")
        with pytest.raises(SystemExit):
            mcp_server.main()
        assert seen == ["read", "dedicated"]
        err = capsys.readouterr().err
        assert "tool-only" not in err and "only-read" not in err
