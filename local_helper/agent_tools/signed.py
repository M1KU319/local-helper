"""Bind a paired App session to its installed Agent tools and local data client.

The host must reattach live accounts and the existing grant at startup. Neither
a model proposal nor this binding creates or extends an authorization.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING

from .. import archive_tools, execution, local_tools, mail_tools, operations as ops
from ..contracts import Conflict
from ..secretary import delegated, inputs
from ..tool_protocol import Receipt, prepare
from ..tool_schema import Tool
from . import host as provider, timezone

if TYPE_CHECKING:
    from . import remote_mail
    from .browser import BrowserSession


@dataclass(frozen=True)
class _Host:
    device: str
    owner: str
    accounts: Callable[[], Iterable[mail_tools.Account]] | None
    remote_accounts: Callable[[], Iterable[remote_mail.Account]] | None
    browser: BrowserSession | None
    tools: tuple[Tool, ...]

    def mailboxes(self, live):
        accounts = self.remote_accounts if live else self.accounts
        boxes = {}
        try:
            for account in accounts() if accounts else ():
                if account.owner != self.device:
                    continue
                if account.id in boxes:
                    raise Conflict("mail_unauthorized", retryable=False)
                boxes[account.id] = account
        except Exception:
            raise Conflict("mail_unauthorized", retryable=False) from None
        return boxes


def _record(conn, key, name, evidence):
    if name.startswith("gmail."):
        for binding, version in evidence:
            conn.execute("INSERT INTO tool_mail_evidence(operation_id,binding,revision) VALUES (%s,%s,%s)",
                         (key, binding, version))


def _check_mail(conn, host, context):
    rows = conn.execute(
        "SELECT e.binding,e.revision,e.record_seq,o.tool FROM tool_mail_evidence e"
        " JOIN tool_operations o USING(operation_id) WHERE o.owner=%s AND o.context_refs=%s::bigint[] AND o.context_refs <> '{}'",
        (host.owner, list(context))).fetchall()
    if not rows:
        return
    directories = {}
    remote = {}
    for row in rows:
        name = row["tool"]
        live = name.startswith("gmail.")
        if live not in directories:
            directories[live] = host.mailboxes(live)
        boxes = directories[live]
        box = next((b for b in boxes.values() if name in b.scopes and
                    b.binding(name).fingerprint == row["binding"]), None)
        if not box:
            raise Conflict("mail_unauthorized", retryable=False)
        if live:
            # The live host version is part of the binding. Compare already observed
            # history IDs only. Delivery checks never issue another Gmail request.
            revision = row["revision"]
            if revision and remote.setdefault(box.id, revision) != revision:
                raise Conflict("mail_changed")
            continue
        delegated.current_mail(conn, box, row)


class Client(provider.Paired):
    def __init__(self, app, services, host, rule, context, message, gate, outbound):
        self._services, self._registration, self._revision = services, host, rule["revision"]
        self._gate, self._outbound = gate, outbound
        self._local = message.permissions["local_only"]
        self._linked = ()
        allowed = set(rule["tools"]) if message.user.strip() else set()
        if message.scope:
            allowed.intersection_update(message.scope.capabilities)
        # Keep the signed atomic reminder/memory port as the only writer for this conversation.
        allowed.difference_update(t.name for t in local_tools.tools(None))
        # A report tells about sources without returning a record of them, so sources() would not name them to the check before a model request.
        allowed.discard("sync.coverage")
        local = local_tools.LocalData(app.pool, app.s, app.ctx.blobs, accounts=host.accounts,
                                 gate=self._check, context=context, allowed=allowed)
        tools = [*host.tools, *timezone.tools()]
        if host.remote_accounts:
            from . import remote_mail
            tools.extend(remote_mail.tools(host.remote_accounts))
        if host.browser:
            from . import browser
            tools.extend(browser.tools(host.browser))
        external = provider.Host(app.pool, (t for t in tools if t.name in allowed),
                                 gate=self._check, guard=self._guard, context=context, observe=_record)
        super().__init__(execution.Client(local, host.owner), provider.Client(external, host.owner))

    def _check_host(self, conn, rule):
        host = self._registration
        if (rule["device_id"] != host.device or rule["revision"] != self._revision
                or self._services.current(host.device) is not host):
            raise Conflict("grant_changed", retryable=False)
        _check_mail(conn, host, self._context)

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
            tool = self._channel(name)._tool(name)
            ops.access(conn, self._owner, name, tool.scope)
            original = delegated.message(conn, context[0], run.device_id)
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

    def observed(self, conn):
        self.recheck(conn)
        return delegated.observed(conn, self._owner, self._revision, self._context, self._linked)

    def sources(self, conn) -> set[str]:
        """The sources of every record these tools have returned to this turn, linked receipts included."""
        seqs = delegated.observed(conn, self._owner, self._revision, self._context, self._linked)
        return {r["source_id"] for r in conn.execute("SELECT DISTINCT source_id FROM records WHERE seq=ANY(%s::bigint[])", (list(seqs),))}

    def _check(self, conn, rule):
        self._check_host(conn, rule)
        self._gate(conn)

    def _guard(self, call, binding):
        if self._local:
            raise Conflict("local_only", retryable=False)
        local_tools.guard(call, binding)
        local_tools.outgoing(call.conn, self.sources(call.conn), binding.to)
        self._outbound(call.conn, binding.to)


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

    def bind(self, device_id, token, *, accounts=None, remote_accounts=None, browser=None, tools=()):
        extras = tuple(tools)
        reserved = {t.name for t in [*local_tools.tools(None), *archive_tools.tools(None)]}
        reserved.update({"changes.apply", "catalog.read", "personal.search", "history.explain"})
        if any(t.name in reserved or t.name.startswith(("mail.", "gmail.", "browser.")) or t.name == "time.convert" for t in extras):
            raise ValueError("cannot replace host tools")
        if browser is not None and browser.device_id != device_id:
            raise ValueError("browser belongs to another device")
        host = _Host(device_id, ops.owner(token), accounts, remote_accounts, browser, extras)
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
        seq, rule = delegated.accepted(app, run, host.owner, gate)
        return Client(app, self, host, rule, (seq, since), run.message, gate, outbound)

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
                message = inputs.stored(delegated.message(conn, seq, device_id)["payload"])

            def check(conn, outbound=False, to=None):
                app._delegated_recheck(conn, delegated.message(conn, seq, device_id), since, outbound, key, to)

            if rule["revision"] != row["revision"]:
                raise Conflict("grant_changed", retryable=False)
            client = Client(app, self, host, rule, context, message, check, lambda c, to: check(c, True, to))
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
