"""Host-owned capabilities scoped to a signed message. Binding never creates a grant.

A trusted ASGI host may supply an existing session, a live Account provider or both::

    from local_helper.secretary.delegated import Services
    from local_helper.secretary.server import Entrance

    def signed_app(settings, device_id, token, accounts, session):
        services = Services()
        services.bind(device_id, token, accounts=accounts, browser=session)
        return Entrance(settings, services=services)

The host supplies its own existing paired-device token and tool_access grant on
each process start. Do not refresh the grant merely to restart. Rebinding on a
live Entrance replaces the old attachment. A supplied session must already be
started for this device. Entrance.shutdown closes it.

For the separate model-free API, use a dedicated installation and credential::

    from local_helper.api import create_tools_app
    from local_helper import browser_tools, mail_tools

    def tools_app(settings, blobs, accounts, session):
        adapters = [*mail_tools.tools(blobs, accounts), *browser_tools.tools(session)]
        return create_tools_app(settings, blobs, adapters=adapters)

The standalone host owns that session's lifetime. An ordinary script passes
its token to tool_client.Client and retains its operation ID to query status.
It cannot continue a signed conversation's operation on the tools API.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING

from .. import archive_tools, execution, local_tools, mail_tools, operations as ops
from ..contracts import Conflict
from ..tool_protocol import Receipt, prepare
from . import MESSAGE, inputs, ledger, watches

if TYPE_CHECKING:
    from ..browser_tools import BrowserSession


@dataclass(frozen=True)
class _Host:
    device: str
    owner: str
    accounts: Callable[[], Iterable[mail_tools.Account]] | None
    browser: BrowserSession | None
    tools: tuple[execution.Tool, ...]

    def mailboxes(self):
        boxes = {}
        try:
            for account in self.accounts() if self.accounts else ():
                if account.owner != self.device:
                    continue
                if account.id in boxes:
                    raise Conflict("mail_unauthorized", retryable=False)
                boxes[account.id] = account
        except Exception:
            raise Conflict("mail_unauthorized", retryable=False) from None
        return boxes


def _delivered(call, seqs):
    if seqs:
        call.conn.execute("INSERT INTO tool_deliveries(operation_id,record_seq)"
                          " SELECT %s, unnest(%s::bigint[])", (call.operation_id, sorted(seqs)))


def _record_archive(tool):
    def execute(call, request):
        value = tool.execute(call, request)
        _delivered(call, archive_tools.observed(value))
        return value

    return replace(tool, execute=execute)


def _record_mail(host, tool):
    """Bind evidence in the same transaction as the read receipt, before delivery."""
    def execute(call, request):
        before = host.mailboxes()
        value = tool.execute(call, request)
        after = host.mailboxes()
        ids = [x.id for x in value.accounts] if isinstance(value, mail_tools.Directory) else [value.account]
        for alias in ids:
            box = before.get(alias)
            if not box or box != after.get(alias) or tool.name not in box.scopes:
                raise Conflict("mail_unauthorized", retryable=False)
            seqs = mail_tools.observed(call.conn, box, request, value)
            _delivered(call, seqs)
            # A listing retains the aggregate revision even for a single-item page.
            seq = next(iter(seqs)) if seqs and not isinstance(value, mail_tools.Listing) else None
            revision = ops.digest(value.revision) if hasattr(value, "revision") else None
            call.conn.execute("INSERT INTO tool_mail_evidence(operation_id,binding,record_seq,revision)"
                              " VALUES (%s,%s,%s,%s)",
                              (call.operation_id, box.binding(tool.name).fingerprint, seq, revision))
        return value

    return replace(tool, execute=execute)


def _check_mail(conn, host, context):
    rows = conn.execute(
        "SELECT e.binding,e.revision,e.record_seq,o.tool FROM tool_mail_evidence e"
        " JOIN tool_operations o USING(operation_id) WHERE o.owner=%s AND o.context_refs=%s::bigint[] AND o.context_refs <> '{}'",
        (host.owner, list(context))).fetchall()
    if not rows:
        return
    boxes = host.mailboxes()
    remote = {}
    for row in rows:
        name = row["tool"]
        box = next((b for b in boxes.values() if name in b.scopes and
                    b.binding(name).fingerprint == row["binding"]), None)
        if not box:
            raise Conflict("mail_unauthorized", retryable=False)
        if box.gmail:
            # The live host version is part of the binding. Compare already observed
            # history IDs only. Delivery checks never issue another Gmail request.
            revision = row["revision"]
            if revision and remote.setdefault(box.id, revision) != revision:
                raise Conflict("mail_changed")
            continue
        watches.bound_source(conn, box.source, box.collector)
        if row["revision"]:
            original = ledger.by_seq(conn, row["record_seq"]) if row["record_seq"] else None
            key = original["ext_id"] if original else None
            if ops.digest(mail_tools._snapshot(conn, box, key)[0]) != row["revision"]:
                raise Conflict("mail_changed")


def _message(conn, seq, device):
    row = ledger.by_seq(conn, seq)
    if not row or row["erased_by"] is not None:
        raise Conflict("erased", retryable=False)
    if row["kind"] != MESSAGE or row["device_id"] != device:
        raise Conflict("not_found", retryable=False)
    current = ledger.head(conn, MESSAGE, row["ext_id"])
    if not current or current["seq"] != seq:
        raise Conflict("erased", retryable=False)
    return row


class Client(execution.Client):
    def __init__(self, app, services, host, revision, context, message, gate, outbound):
        self._services, self._registration, self._revision = services, host, revision
        self._gate, self._outbound = gate, outbound
        self._local = message.permissions["local_only"]
        # Reads use the same grant-filtered implementation as /v1/tools.
        # Reminder and memory edits stay on the signed atomic ledger port.
        self._linked = ()
        tools = [_record_archive(t) for t in archive_tools.tools(app.ctx.blobs)]
        tools.extend(host.tools)
        if host.accounts:
            tools.extend(_record_mail(host, t) for t in mail_tools.tools(app.ctx.blobs, host.accounts))
        if host.browser:
            from .. import browser_tools
            tools.extend(browser_tools.tools(host.browser))
        if message.scope:
            tools = [t for t in tools if t.name in message.scope.capabilities]
        if not message.user.strip():
            tools = []
        kernel = execution.Kernel(app.pool, app.s, tools, gate=self._check, guard=self._guard, context=context)
        super().__init__(kernel, host.owner)

    def _check_host(self, conn, rule):
        host = self._registration
        if (rule["device_id"] != host.device or rule["revision"] != self._revision
                or self._services.current(host.device) is not host):
            raise Conflict("grant_changed", retryable=False)
        _check_mail(conn, host, self._host.context)

    def recheck(self, conn):
        """Recheck previously supplied observations at the next Agent delivery boundary."""
        self._check_host(conn, ops.access(conn, self._owner, lock=True))

    def linked(self, app, conn, run, keys, *, include=False):
        """Resolve explicit references from the same device and conversation, never by a supplied grant."""
        self.recheck(conn)
        items = []
        for key in keys:
            row = ops.find(conn, self._owner, key)
            context = tuple(row["context_refs"])
            if len(context) != 2 or row["revision"] != self._revision:
                raise Conflict("not_found", retryable=False)
            name = row["tool"]
            tool = self._tool(name)
            ops.access(conn, self._owner, name, tool.scope)
            original = _message(conn, context[0], run.device_id)
            p = original["payload"]
            if p["conversation_id"] != run.conversation or p["turn"] >= run.turn:
                raise Conflict("not_found", retryable=False)
            app._delegated_recheck(conn, original, context[1], False, key)
            _check_mail(conn, self._registration, list(context))
            if include:
                data = self._services.peek(self._registration, key) if row["state"] == "confirmed" else None
                items.append(dict(name=name, operation_id=key, state=row["state"], code=row["code"], data=data,
                                  evidence={} if data is not None else {"content": "not_retained"}))
        self._linked = tuple(keys)
        return items

    def observed(self, conn) -> set[int]:
        """Exact returned versions for this signed entrance and validated earlier receipts."""
        self.recheck(conn)
        rows = conn.execute(
            "SELECT d.record_seq FROM tool_operations o JOIN tool_deliveries d USING(operation_id)"
            " WHERE o.owner=%s AND o.revision=%s AND o.context_refs <> '{}' AND o.state='confirmed'"
            " AND (o.context_refs=%s::bigint[] OR o.operation_id=ANY(%s::uuid[]))",
            (self._owner, self._revision, list(self._host.context), list(self._linked)))
        return {r["record_seq"] for r in rows}

    def _check(self, conn, rule):
        self._check_host(conn, rule)
        self._gate(conn)

    def _guard(self, call, binding):
        if self._local:
            raise Conflict("local_only", retryable=False)
        local_tools.guard(call, binding)
        self._outbound(call.conn)


class Services:
    def __init__(self):
        self._lock = Lock()
        self._devices = {}
        self._recent = {}

    def peek(self, host, key):
        with self._lock:
            item = self._recent.get((host.device, key))
            if self._devices.get(host.device) is host and item and item[0] > monotonic():
                return item[1]
        return None

    def consume(self, device, items):
        """Consume only as a group, after all grants and actual dispatch budgets pass."""
        with self._lock:
            bodies = {(device, i["operation_id"]): i["data"] for i in items if i["data"] is not None}
            now = monotonic()
            if any(k not in self._recent or self._recent[k][0] <= now or self._recent[k][1] is not data
                   for k, data in bodies.items()):
                raise Conflict("grant_changed", retryable=False)
            for k in bodies:
                del self._recent[k]

    def _keep(self, host, receipt):
        with self._lock:
            if self._devices.get(host.device) is host:
                now = monotonic()
                self._recent = {k: v for k, v in self._recent.items() if v[0] > now}
                if len(self._recent) >= 16:
                    self._recent.pop(next(iter(self._recent)))
                self._recent[host.device, receipt.operation_id] = now + 300, receipt.data

    def current(self, device_id):
        with self._lock:
            return self._devices.get(device_id)

    def bind(self, device_id, token, *, accounts=None, browser=None, tools=()):
        extras = tuple(tools)
        reserved = {t.name for t in [*local_tools.tools(None), *archive_tools.tools(None)]}
        reserved.update({"changes.apply", "catalog.read", "personal.search", "history.explain"})
        if any(t.name in reserved or t.name.startswith(("mail.", "browser.")) for t in extras):
            raise ValueError("cannot replace host tools")
        if browser is not None and browser.device_id != device_id:
            raise ValueError("browser belongs to another device")
        host = _Host(device_id, ops.owner(token), accounts, browser, extras)
        with self._lock:
            old = self._devices.get(device_id)
            self._devices[device_id] = host
            self._recent = {k: v for k, v in self._recent.items() if k[0] != device_id}
        if old and old.browser and old.browser is not browser:
            old.browser.close()

    def close(self):
        with self._lock:
            old, self._devices = self._devices, {}
            self._recent.clear()
        for host in old.values():
            if host.browser:
                host.browser.close()

    def client(self, app, run, *, gate, outbound, since):
        host = self.current(run.device_id)
        if not host:
            return None
        with app.pool.connection() as conn:
            gate(conn)
            rule = ops.access(conn, host.owner)
            row = ledger.head(conn, MESSAGE, run.message_id)
            if not row or row["device_id"] != run.device_id or rule["device_id"] != run.device_id:
                raise Conflict("unauthorized", retryable=False)
            message = inputs.stored(row["payload"])
            if message != run.message:
                raise Conflict("unauthorized", retryable=False)
        return Client(app, self, host, rule["revision"], (row["seq"], since), message, gate, outbound)

    def operation(self, app, device_id, operation_id, action, args=None):
        request = prepare(operation_id)
        if isinstance(request, Receipt):
            return request
        key = request.operation_id
        try:
            host = self.current(device_id)
            if not host:
                raise Conflict("not_found", retryable=False)
            with app.pool.connection() as conn:
                rule = ops.access(conn, host.owner)
                row = ops.find(conn, host.owner, key)
                context = row["context_refs"]
                if rule["device_id"] != device_id or len(context) != 2:
                    raise Conflict("not_found", retryable=False)
                seq, since = context
                message = inputs.stored(_message(conn, seq, device_id)["payload"])

            def check(conn, outbound=False):
                app._delegated_recheck(conn, _message(conn, seq, device_id), since, outbound, key)

            client = Client(app, self, host, row["revision"], context, message, check, lambda c: check(c, True))
            if action in ("status", "result", "cancel"):
                return getattr(client, action)(key)
            if action != "resume" or not isinstance(args, dict):
                raise Conflict("invalid_schema")
            if ops.digest(args) != row["request_hash"]:
                raise Conflict("operation_conflict", retryable=False)
            if row["state"] != "waiting":
                return client.result(key)
            result = client.call(row["tool"], args, key)
            if (result.state == "confirmed" and result.data is not None
                    and client.describe_tool(row["tool"])["effect"] == "read"):
                self._keep(host, result)
            return result
        except Conflict as exc:
            return Receipt(key, "failed", exc.result.code, retryable=exc.result.retryable)
