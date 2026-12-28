"""Standard MCP view of one explicitly authorized, local-only tool host."""
from __future__ import annotations

from dataclasses import asdict
import json
from uuid import uuid4

from anyio import to_thread
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import TypeAdapter, ValidationError

from .contracts import Conflict
from .tool_client import Client
from .tool_protocol import Describe, Operation, Receipt, RequestArgs, rejected


OPERATIONS = {
    "operation.status": "Check the current state of your operation.",
    "operation.result": "Retrieve your operation receipt and any retained result.",
    "operation.cancel": "Request cancellation. Check the receipt for the actual state.",
}
RECEIPT = TypeAdapter(Receipt).json_schema()
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, open_world_hint=False)


def _tool(desc):
    """Nest the host's exact contracts, keeping JSON Schema references at document scope."""
    read = desc["scope"] == "read"
    params = RequestArgs.model_json_schema()
    params.pop("$defs", None)  # JsonValue is replaced by this tool's concrete input.
    params["properties"].pop("name")
    params["required"] = ["args"] if read else ["operation_id", "args"]
    params["properties"]["operation_id"]["format"] = "uuid"
    args = dict(desc["input"])
    if defs := args.pop("$defs", None):
        params["$defs"] = defs
    params["properties"]["args"] = args
    output = dict(RECEIPT, properties=dict(RECEIPT["properties"]))
    data = dict(desc["output"])
    if defs := data.pop("$defs", None):
        output["$defs"] = defs
    output["properties"]["data"] = {"anyOf": [data, {"type": "null"}]}
    return Tool(name=desc["name"], description=desc["description"], annotations=READ if read else WRITE,
                input_schema=params, output_schema=output)


class LocalTools(MCPServer):
    """The service credential belongs to this process, never to the tool arguments."""

    def __init__(self, client: Client):
        super().__init__("local-helper-tools", instructions=(
            "Local tools only. Pass parameters in args. Each write requires a fresh operation_id (UUID). "
            "Reuse the same ID and arguments when retrying. Check operation.status or operation.result "
            "if a response was lost. Only confirmed receipts verify completion. Use tool.describe for errors."))
        self.client = client

    def _describe(self, name):
        desc = self.client.describe_tool(name)
        if (desc["name"] != name or desc["effect"] not in ("read", "local")
                or name in OPERATIONS or name == "tool.describe"):
            raise Conflict("tool_unavailable", retryable=False)
        return desc

    def _discover(self):
        tools = []
        try:
            for item in self.client.list_tools():
                if item["effect"] in ("read", "local"):
                    tools.append(_tool(self._describe(item["name"])))
        except Conflict:
            return []  # Expired or changed grant. Never substitute a previous discovery.
        except OSError:
            raise ToolError("transport_error") from None
        tools.append(Tool(name="tool.describe", description="Get one authorized parameter, result, error and evidence contract.",
                          input_schema=Describe.model_json_schema(), annotations=READ))
        for name, description in OPERATIONS.items():
            tools.append(Tool(name=name, description=description,
                              input_schema=Operation.model_json_schema(), output_schema=RECEIPT,
                              annotations=WRITE if name == "operation.cancel" else READ))
        return tools

    async def list_tools(self):
        return await to_thread.run_sync(self._discover)

    def _invoke(self, name, values):
        try:
            if name == "tool.describe":
                return self._describe(Describe.model_validate(values).name)
            if name in OPERATIONS:
                request = Operation.model_validate(values)
                return getattr(self.client, name.partition(".")[2])(request.operation_id)
            desc = self._describe(name)
            if "name" in values:
                return rejected(values, [{"loc": ("name",), "type": "extra_forbidden"}])
            if desc["scope"] == "read" and "operation_id" not in values:
                values = dict(values, operation_id=str(uuid4()))
            request = RequestArgs.model_validate(dict(name=name, **values))
            return self.client.call(**request.model_dump())
        except ValidationError as exc:
            return rejected(values, exc.errors(include_input=False, include_url=False))
        except Conflict as exc:
            result = exc.result
            code, evidence = result.code, result.evidence
        except OSError:
            # Only discovery/description errors arrive here. Client.call preserves unknown dispatches.
            code, evidence = "transport_error", {}
        key = rejected(values, []).operation_id
        return Receipt(key, "failed", code, evidence=evidence)

    async def call_tool(self, name, arguments, context=None):
        # A slow call must not prevent another MCP request from checking or cancelling it.
        value = await to_thread.run_sync(self._invoke, name, arguments)
        payload = asdict(value) if isinstance(value, Receipt) else value
        return CallToolResult(content=[TextContent(text=json.dumps(payload, ensure_ascii=False))],
                              structured_content=payload, is_error=payload.get("state") == "failed")
