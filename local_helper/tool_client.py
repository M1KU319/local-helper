"""Non-privileged Python and terminal client for a local tool host. No config or model discovery."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
import sys

import httpx
from pydantic import TypeAdapter

from .contracts import Conflict
from .tool_protocol import Receipt, check_name, prepare


_RECEIPT = TypeAdapter(Receipt)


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
            status = response.status_code
            if status in (401, 403):
                body = response.json()
                code = body.get("detail") if isinstance(body, dict) else None
                if code in ("scope_denied", "revoked", "tool_unavailable"):
                    raise Conflict(code, retryable=False)
            rejected = status == 422 and response.headers.get("X-Tool-Rejection") == "envelope"
            if status != 200 and not rejected:
                raise OSError(f"tool host HTTP {status}")
            if action in ("", "describe") and not rejected:
                return response.json()
            receipt = _RECEIPT.validate_json(response.content, strict=True)
            if rejected:
                if receipt.state != "failed" or receipt.evidence.get("dispatched") is not False:
                    raise OSError("invalid rejection")
                if action == "describe":
                    raise Conflict(receipt.code, **receipt.evidence)
            if receipt.operation_id != params["operation_id"]:
                raise OSError("mismatched operation")
            return receipt
        except (httpx.HTTPError, ValueError):
            raise OSError("transport_error") from None

    def list_tools(self):
        return self._request()

    def describe_tool(self, name):
        check_name(name)
        return self._request("describe", name=name)

    def _operation(self, action, operation_id, **call):
        req = prepare(operation_id, **call)
        if isinstance(req, Receipt):
            return req
        try:
            return self._request(action, **req.model_dump())
        except Conflict as error:
            return Receipt(req.operation_id, "failed", error.result.code, retryable=error.result.retryable)
        except OSError:
            # A missing or unrecognizable receipt is not evidence that dispatch failed.
            return Receipt(req.operation_id, "unknown", "transport_error")

    def call(self, name, args, operation_id=None, timeout=60):
        return self._operation("call", operation_id, name=name, args=args, timeout=timeout)

    def status(self, operation_id):
        return self._operation("status", operation_id)

    def result(self, operation_id):
        return self._operation("result", operation_id)

    def cancel(self, operation_id):
        return self._operation("cancel", operation_id)


def main():
    parser = argparse.ArgumentParser(description="Use LOCAL_HELPER_TOOL_URL and LOCAL_HELPER_TOOL_TOKEN.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    commands.add_parser("describe").add_argument("name")
    invoke = commands.add_parser("call", help="Read one JSON object of tool arguments from stdin.")
    invoke.add_argument("name")
    invoke.add_argument("--id", default=None)
    invoke.add_argument("--timeout", default=60, help="Seconds, greater than zero and at most 1800.")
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
                try:
                    params = json.load(sys.stdin)
                except json.JSONDecodeError:
                    params = None  # Rejected by the same envelope check as non-object input.
                try:
                    timeout = float(args.timeout)
                except ValueError:
                    timeout = args.timeout
                result = asdict(client.call(args.name, params, args.id, timeout))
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
