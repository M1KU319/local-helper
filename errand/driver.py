"""Use the existing Browser Use MCP server without launching an Agent."""
from __future__ import annotations

import json
import os
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import anyio
from anyio.from_thread import start_blocking_portal
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

HERE = Path(__file__).resolve().parent


class Rejected(OSError):
    """The trusted server returned a terminal error. The claim still needs checking."""


class BrowserUse:
    """One lazy stdio connection. Only the host chooses the executable and modules."""

    def __init__(self, run: Path, *, node: Path | None = None, modules: Path | None = None):
        self.run, self.node, self.modules = run, node, modules
        self.stack = ExitStack()
        self.client = None

    def close(self):
        self.client = None
        self.stack.close()

    def _start(self, timeout: float):
        node = self.node or Path(json.loads((HERE / "mcp.json").read_text())["mcpServers"]["errand"]["command"])
        if not node.is_absolute():
            raise ValueError("absolute Node executable required")
        env = dict(ERRAND_RUN=str(self.run.resolve()), ERRAND_PYTHON=sys.executable, NO_PROXY="*", no_proxy="*")
        if self.modules:
            env["ERRAND_BROWSER_MODULES"] = str(self.modules.resolve())
        params = StdioServerParameters(command=str(node), args=["browser.mjs"], cwd=HERE, env=env)
        self.portal = self.stack.enter_context(start_blocking_portal())
        stderr = self.stack.enter_context(open(os.devnull, "w"))
        transport = stdio_client(params, errlog=stderr)
        client = Client(transport, read_timeout_seconds=timeout)
        self.client = self.stack.enter_context(self.portal.wrap_async_context_manager(client))

    async def _call(self, name, args, deadline):
        with anyio.fail_after(max(0, deadline - time.monotonic())):
            return await self.client.call_tool(name, args)

    def __call__(self, name: str, args: dict, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        try:
            if self.client is None:
                if name != "open":
                    raise OSError("no active browser")
                self._start(timeout)
            response = self.portal.call(self._call, name, args, deadline)
        except Exception:
            self.close()
            raise
        if response.is_error:
            raise Rejected("browser action rejected")
        if len(response.content) != 1 or response.content[0].type != "text":
            raise OSError("unverified browser action")
        return response.content[0].text
