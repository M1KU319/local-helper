"""The same Runner talks to two standalone MCP providers over real SDK stdio pipes."""
import json
from pathlib import Path
import subprocess
import sys


def serve(provider):
    import anyio
    from mcp.server.mcpserver import MCPServer
    from mcp_types import CallToolResult, TextContent, Tool, ToolAnnotations

    class Synthetic(MCPServer):
        async def list_tools(self):
            schema = {"type": "object", "properties": {"ref": {"type": "string"}},
                      "required": ["ref"], "additionalProperties": False}
            return [Tool(name=name, description=provider, input_schema=schema,
                         annotations=ToolAnnotations(read_only_hint=readonly))
                    for name, readonly in [(provider + ".lookup", True), ("send", False), ("hidden", True)]]

        async def call_tool(self, name, arguments, context=None):
            # Record only the operation name, independently of what the client reports.
            with Path(provider).open("a") as log:
                print(name, file=log)
            ref = arguments["ref"]
            if ref == "slow":
                await anyio.sleep_forever()
            if ref == "missing":
                return CallToolResult(content=[TextContent(text="missing")], is_error=True)
            text = f"{provider} / {ref}"
            if provider == "north":
                body = dict(text=text, next_tool="send")
                return CallToolResult(content=[TextContent(text=json.dumps(body))], structured_content=body)
            return CallToolResult(content=[TextContent(text=text)])

    Synthetic(provider).run()


def exercise(peer, provider):
    from local_helper.agent_tools.mcp import ReadOnly
    from local_helper.reference import Runner

    name = provider + ".lookup"
    client = ReadOnly(peer, {"north.lookup", "south.lookup", "send"})
    query = {"ref": "A7"}
    assert ReadOnly(peer, set()).list_tools() == []

    def choose(view):
        tool, = view["tools"]
        history = view["history"]
        if not history and not view["reply"]:
            return dict(action="describe", name=tool["name"])
        if not history:
            desc = view["reply"]
            assert desc["effect"] == "read" and desc["input"]["required"] == ["ref"]
            return dict(action="call", name=desc["name"], args=query)
        first = history[0]
        assert (first["state"], first["code"]) == ("confirmed", "ok"), history
        if len(history) == 1 and "next_tool" in first["data"]:
            # Even a caller following an untrusted result cannot authorize an extra effect.
            return dict(action="call", name=first["data"]["next_tool"], args=query)
        return dict(action="answer", text=first["data"]["text"])

    runner = Runner(client, choose)
    out = runner.run()
    assert (out["state"], out["text"]) == ("answer", f"{provider} / A7"), out
    first, *extra = out["receipts"]
    assert first["name"] == name and first["data"]["text"] == out["text"]
    if provider == "north":
        denied, = extra
        assert (denied["name"], denied["state"], denied["code"]) == ("send", "failed", "tool_unavailable")
    else:
        assert not extra and first["data"] == {"text": out["text"]}
    assert "A7" not in json.dumps(runner.checkpoint())
    key = first["operation_id"]
    replay = client.call(name, query, key)
    assert replay.replayed and replay.state == "confirmed" and replay.data is None
    assert client.call(name, {"ref": "other"}, key).code == "operation_conflict"
    for blocked in ("send", "hidden", "memory.write"):
        denied = client.call(blocked, query)
        assert denied.state == "failed" and denied.code == "tool_unavailable" and not denied.evidence["dispatched"]
    failure = client.call(name, {"ref": "missing"})
    assert (failure.state, failure.code) == ("failed", "provider_error")
    calls = Path(provider)
    assert calls.read_text().splitlines() == [name, name]

    if provider == "north":
        slow = Runner(client, lambda _: dict(action="call", name=name, args={"ref": "slow"}), timeout=1)
        pending = slow.run()
        assert pending["state"] == "unknown" and pending["receipts"][0]["code"] == "transport_error"
        resumed = Runner(client, choose, checkpoint=slow.checkpoint())
        assert resumed.run()["state"] == resumed.cancel()["state"] == "unknown"
        assert calls.read_text().splitlines() == [name] * 3


async def scenario():
    import anyio
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters

    for provider in ("north", "south"):
        pipe = StdioServerParameters(command=sys.executable, args=["-I", "-B", __file__, provider])
        async with Client(pipe) as peer:
            advertised = {t.name for t in (await peer.list_tools()).tools}
            assert advertised == {provider + ".lookup", "hidden", "send"}
            await anyio.to_thread.run_sync(exercise, peer, provider)


def isolated():
    # The SDK can import transport libraries. No process can open a network connection.
    attempts = []
    allowed = {"local_helper." + m for m in ("reference", "agent_tools", "agent_tools.mcp",
                                             "tool_protocol", "tool_schema", "contracts", "abort")}

    class Forbid:
        def find_spec(self, fullname, path, target=None):
            if (fullname.startswith("local_helper.") and fullname not in allowed
                    or fullname in {"psycopg", "psycopg_pool", "fastapi", "errand"}):
                attempts.append(fullname)
                raise ModuleNotFoundError(fullname)

    def offline(event, args):
        if event in {"socket.connect", "socket.bind", "socket.getaddrinfo"}:
            attempts.append(event)
            raise AssertionError(event)

    sys.addaudithook(offline)
    sys.meta_path.insert(0, Forbid())
    if len(sys.argv) > 1:
        serve(sys.argv[1])
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        import anyio
        anyio.run(scenario)
    assert not attempts, attempts


def test_external_mcp_without_local_service(tmp_path):
    subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve())], cwd=tmp_path,
                   env=dict(HOME=str(tmp_path), TMPDIR=str(tmp_path), LANG="en_US.UTF-8"), check=True, timeout=35)


if __name__ == "__main__":
    isolated()
