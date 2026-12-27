"""Non-privileged Python and terminal client for a local tool host. No config or model discovery."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
import sys
from uuid import uuid4

import httpx

from .contracts import Conflict
from .execution import Receipt


class Client:
    def __init__(self, url: str, token: str, *, http=None):
        if http is None:
            address = httpx.URL(url)
            if (address.scheme not in ("http", "https") or address.host not in ("127.0.0.1", "::1")
                    or address.userinfo or address.path != "/" or address.query or address.fragment):
                raise ValueError("Use an explicit loopback server address.")
        self._owned = http is None
        self.http = http or httpx.Client(base_url=url, trust_env=False)
        self.headers = {"Authorization": f"Bearer {token}"}

    def close(self):
        if self._owned:
            self.http.close()

    def _request(self, action="", **params):
        path = "/v1/tools" + ("/" + action if action else "")
        options = {"timeout": params.get("timeout", 60) + 5} if self._owned else {}
        try:
            response = self.http.request("POST" if action else "GET", path, headers=self.headers,
                                         json=params or None, follow_redirects=False, **options)
        except httpx.TransportError:
            raise OSError("transport_error") from None
        if response.status_code in (401, 403):
            raise Conflict(response.json()["detail"], retryable=False)
        if response.status_code != 200:
            raise OSError(f"tool host HTTP {response.status_code}")
        return response.json()

    def list_tools(self):
        return self._request()

    def describe_tool(self, name):
        return self._request("describe", name=name)

    def call(self, name, args, operation_id=None, timeout=60):
        key = str(uuid4()) if operation_id is None else operation_id
        try:
            return Receipt(**self._request("call", name=name, args=args, operation_id=key, timeout=timeout))
        except OSError:
            # A transport failure does not imply failure of the effect. Do not resubmit.
            return Receipt(key, "unknown", "transport_error")

    def status(self, operation_id):
        return Receipt(**self._request("status", operation_id=operation_id))

    def result(self, operation_id):
        return Receipt(**self._request("result", operation_id=operation_id))

    def cancel(self, operation_id):
        return Receipt(**self._request("cancel", operation_id=operation_id))


def main():
    parser = argparse.ArgumentParser(description="Use LOCAL_HELPER_TOOL_URL and LOCAL_HELPER_TOOL_TOKEN.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    commands.add_parser("describe").add_argument("name")
    invoke = commands.add_parser("call", help="Read one JSON object of tool arguments from stdin.")
    invoke.add_argument("name")
    invoke.add_argument("--id", default=None)
    for cmd in ("status", "result", "cancel"):
        commands.add_parser(cmd).add_argument("id")
    args = parser.parse_args()
    try:
        client = Client(os.environ["LOCAL_HELPER_TOOL_URL"], os.environ["LOCAL_HELPER_TOOL_TOKEN"])
        try:
            if args.command == "list":
                result = client.list_tools()
            elif args.command == "describe":
                result = client.describe_tool(args.name)
            elif args.command == "call":
                result = asdict(client.call(args.name, json.load(sys.stdin), args.id))
            else:
                result = asdict(getattr(client, args.command)(args.id))
        finally:
            client.close()
    except Conflict as error:
        parser.error(error.result.code)
    except (KeyError, ValueError, OSError):
        parser.error("Check the loopback host, tool credential, connection and JSON input.")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
