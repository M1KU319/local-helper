"""An optional, independent MCP reader for Runner. The host owns the SDK connection.

Run the synchronous caller in an AnyIO worker thread. Use only with a provider
and exact read capabilities the host trusts independently. Server annotations can
narrow that list, never grant access. No signed context, credentials or ledger.
"""
from dataclasses import replace
from threading import Lock
from time import monotonic

from anyio import fail_after, from_thread

from ..contracts import Conflict
from ..tool_protocol import Receipt, prepare
from ..tool_schema import digest


class ReadOnly:
    def __init__(self, client, names):
        self.client, self.names = client, frozenset(names)
        self._receipts = {}
        self._lock = Lock()

    async def _discover(self):
        tools, seen, cursor = {}, set(), None
        with fail_after(30):
            while cursor not in seen:
                seen.add(cursor)
                page = await self.client.list_tools(cursor=cursor)
                for t in page.tools:
                    if t.name in self.names and t.annotations and t.annotations.read_only_hint is True:
                        tools[t.name] = dict(name=t.name, description=t.description or "", effect="read",
                                             input=t.input_schema, output=t.output_schema)
                cursor = page.next_cursor
                if cursor is None:
                    return tools
        raise Conflict("invalid_cursor")

    def list_tools(self):
        try:
            return list(from_thread.run(self._discover).values())
        except Exception:
            raise Conflict("provider_unavailable") from None

    def describe_tool(self, name):
        for entry in self.list_tools():
            if entry["name"] == name:
                return entry
        raise Conflict("tool_unavailable", retryable=False)

    def call(self, name, args, operation_id=None, timeout=60):
        request = prepare(operation_id, name=name, args=args, timeout=timeout)
        if isinstance(request, Receipt):
            return request
        key, fingerprint = request.operation_id, digest([name, args])
        deadline = monotonic() + request.timeout
        try:
            self.describe_tool(name)
        except Conflict as problem:
            return Receipt(key, "failed", problem.result.code, evidence={"dispatched": False})
        with self._lock:
            if key in self._receipts:
                saved, previous = self._receipts[key]
                if fingerprint != saved:
                    return Receipt(key, "failed", "operation_conflict")
                return previous
            remaining = deadline - monotonic()
            if remaining <= 0:
                return Receipt(key, "failed", "timeout", evidence={"dispatched": False})
            self._receipts[key] = (fingerprint, Receipt(key, "running", "running"))
        try:
            reply = from_thread.run(self.client.call_tool, name, args, remaining)
            if reply.is_error:
                result = Receipt(key, "failed", "provider_error")
            elif reply.structured_content is not None:
                result = Receipt(key, "confirmed", "ok", reply.structured_content)
            elif len(reply.content) == 1 and reply.content[0].type == "text":
                result = Receipt(key, "confirmed", "ok", {"text": reply.content[0].text})
            else:
                result = Receipt(key, "failed", "unsupported_content")
        except Exception:
            result = Receipt(key, "unknown", "transport_error")
        with self._lock:
            self._receipts[key] = (fingerprint, replace(result, data=None, replayed=True))
        return result

    def result(self, operation_id):
        request = prepare(operation_id)
        if isinstance(request, Receipt):
            return request
        key = request.operation_id
        with self._lock:
            if key not in self._receipts:
                return Receipt(key, "unknown", "not_retained")
            return self._receipts[key][1]

    # No cancellation primitive on this provider. Do not invent a successful cancellation.
    status = cancel = result
