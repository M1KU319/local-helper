"""Shared read-only mail contracts, MIME traversal and capability-bound paging.
No transport, credential discovery, database or provider implementation.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from email.message import EmailMessage
from functools import partial
import json
import time
from typing import Annotated, Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field

from .contracts import Conflict, Contract
from .textview import MAIL, email_parts
from .tool_schema import Tool, digest

Provider = Literal["local", "gmail"]
Key = Annotated[str, Field(min_length=1, max_length=1024)]


class Page(Contract):
    limit: int = Field(20, ge=1, le=100)
    cursor: str | None = Field(None, min_length=1, max_length=8192)


class Search(Page):
    account: Key
    q: str | None = Field(None, min_length=1, max_length=1024)


class Thread(Page):
    account: Key
    thread_id: Key


class Attachments(Page):
    account: Key
    id: Key


class Read(Contract):
    account: Key
    id: Key
    offset: int = Field(0, ge=0)
    size: int = Field(8192, ge=1, le=65536)


class Attachment(Read):
    attachment: Key


class AccountInfo(Contract):
    id: str
    provider: Provider
    restricted: bool


class Directory(Contract):
    accounts: list[AccountInfo]
    next_cursor: str | None


class Header(Contract):
    id: str
    thread_id: str
    date_ms: int
    time_source: str
    headers_partial: bool = False
    message_id: str | None
    sender: str | None
    to: str | None
    cc: str | None
    subject: str | None


class Meta(Contract):
    provider: Provider
    account: str
    checked_ms: int
    last_received_ms: int | None
    revision: str


class Listing(Meta):
    messages: list[Header]
    next_cursor: str | None


class Document(Meta):
    header: Header
    body: str
    total: int
    next_offset: int | None


class File(Contract):
    id: str
    filename: str | None
    mime: str
    size: int | None


class Files(Meta):
    attachments: list[File]
    next_cursor: str | None


class Chunk(Meta):
    attachment: File
    data_base64: str
    total: int
    next_offset: int | None


@dataclass(frozen=True)
class Part:
    """One MIME node. Never materialize an attachment until its own handle is selected."""
    meta: EmailMessage
    children: Iterable | None
    read: Callable[[], bytes]
    size: int | None = None
    locator: str | None = None
    text: Callable[[], bytes] | None = None


def _parts(node, parse, want_text, depth=0):
    if depth > 40:
        raise Conflict("mail_unsupported_part", retryable=False)
    part = parse(node)
    meta = part.meta
    if not meta.get_filename() and meta.get_content_disposition() in (None, "inline"):
        mime = meta.get_content_type()
        if mime.startswith("multipart/") and part.children is not None:
            for child in part.children:
                yield from _parts(child, parse, want_text, depth + 1)
            return
        if mime in ("text/plain", "text/html") and part.locator is None:
            if want_text:
                if part.text is not None:
                    meta.set_payload(part.text())
                yield meta, None
            return
    yield meta, part


def _chunk(whole, request):
    if request.offset > len(whole):
        raise Conflict("mail_invalid_offset", retryable=False)
    end = min(request.offset + request.size, len(whole))
    return whole[request.offset:end], len(whole), end if end < len(whole) else None


def _content(binding, request, header, root, parse, marker):
    message = EmailMessage(policy=MAIL)
    message.make_mixed()
    files = []
    for meta, part in _parts(root, parse, type(request) is Read):
        if part is None:
            message.attach(meta)
            continue
        name, mime = meta.get_filename(), meta.get_content_type()
        key = digest([binding.fingerprint, request.id, len(files), name, mime, part.size, part.locator])
        item = File(id=key, filename=name, mime=mime, size=part.size)
        if isinstance(request, Attachment) and request.attachment == key:
            data, total, end = _chunk(part.read(), request)
            return dict(attachment=item, data_base64=base64.b64encode(data).decode(), total=total, next_offset=end), None
        files.append(item)
    if isinstance(request, Attachment):
        raise Conflict("mail_not_found", retryable=False)
    if isinstance(request, Attachments):
        files, more = _page(files, request, marker)
        return dict(attachments=files), more
    text, total, end = _chunk(email_parts(message)[0], request)
    return dict(header=header, body=text, total=total, next_offset=end), None


def _page(rows, request, start):
    start = start or 0
    end = start + request.limit
    return rows[start:end], end if end < len(rows) else None


def _read(source, binding, request, marker):
    if isinstance(request, Search):
        messages, more = source.search(request, marker)
        return dict(messages=messages), more
    if isinstance(request, Thread):
        messages, more = _page(source.thread(request.thread_id), request, marker)
        return dict(messages=messages), more
    header, root = source.message(request.id)
    return _content(binding, request, header, root, partial(source.part, request.id), marker)


ERRORS = {
    "mail_unauthorized": "A matching host mailbox grant is required.",
    "mail_not_found": "Read the current message or attachment list.",
    "mail_unavailable": "Check availability of the bound provider or local source.",
    "mail_unsupported_part": "This MIME attachment cannot be returned losslessly.",
    "mail_invalid_offset": "Use a nonnegative offset within the material.",
    "mail_invalid_id": "Use the exact provider ID returned by this account.",
    "invalid_cursor": "Use a recent cursor for this account, operation and selection.",
    "stale_cursor": "The mailbox changed. Start again on the first page.",
    "mail_changed": "The mailbox changed during the read. Refresh.",
}


def register(prefix, accounts, account_type, connect, *, errors, check_source=None, delivered=None):
    """Construct a registry-local cursor key. Neither a cursor nor an account alias grants access."""
    codec = Fernet(Fernet.generate_key())

    def permitted(call, name):
        own = {}
        for account in accounts():
            if not isinstance(account, account_type):
                raise Conflict("mail_unauthorized", retryable=False)
            if account.owner == call.device_id:
                if account.id in own:
                    raise Conflict("mail_unauthorized", retryable=False)
                own[account.id] = account
        return {k: a for k, a in own.items() if name in a.scopes and
                (call.targets is None or f"{prefix}:{k}" in call.targets)}

    def listing(call, name):
        live = []
        for account in permitted(call, name).values():
            if check_source:
                try:
                    check_source(call, account)
                except Conflict:
                    continue
            live.append(account)
        return sorted(live, key=lambda item: item.id)

    def run(call, request, name, output):
        call.check()
        account = binding = None
        if type(request) is not Page:
            call.require(f"{prefix}:{request.account}")
            account = permitted(call, name).get(request.account)
            if not account:
                raise Conflict("mail_unauthorized", retryable=False)
            binding = account.binding(name)

        def check():
            call.check()
            if permitted(call, name).get(account.id) != account:
                raise Conflict("mail_unauthorized", retryable=False)
            if check_source:
                check_source(call, account)

        condition = digest([call.device_id, call.revision, name, binding.fingerprint if binding else None,
                            request.model_dump(exclude={"limit", "cursor"})])
        prior = marker = None
        if isinstance(request, Page) and request.cursor:
            try:
                key, prior, marker = json.loads(codec.decrypt(request.cursor, ttl=600))
            except (InvalidToken, ValueError):
                raise Conflict("invalid_cursor", retryable=False) from None
            if key != condition:
                raise Conflict("invalid_cursor", retryable=False)

        if account:
            check()
            source = connect(call, account, binding, check)
            revision, last_received = source.snapshot(request)
        else:
            rows = listing(call, name)
            revision = digest([item.binding(name).fingerprint for item in rows])
        if prior is not None and prior != revision:
            raise Conflict("stale_cursor", retryable=False)
        if account:
            data, more = _read(source, account.binding(f"{prefix}.attachment"), request, marker)
            check()
            if source.snapshot(request)[0] != revision:
                raise Conflict("mail_changed")
            check()
            data.update(provider=account.provider, account=account.id, checked_ms=time.time_ns() // 1_000_000,
                        last_received_ms=last_received, revision=revision)
            selected = [account]
            if account.restricted:
                call.protect()
        else:
            selected, more = _page(rows, request, marker)
            if listing(call, name) != rows:
                raise Conflict("mail_changed")
            data = dict(accounts=[AccountInfo(id=a.id, provider=a.provider, restricted=a.restricted)
                                  for a in selected])
        if isinstance(request, Page):
            page = json.dumps([condition, revision, more]).encode()
            data["next_cursor"] = codec.encrypt(page).decode() if more is not None else None
        result = output(**data)
        if delivered is not None:
            delivered(call, name, request, result, selected)
        return result

    def tool(suffix, about, params, output):
        name = f"{prefix}.{suffix}"
        return Tool(name, about, params, output, lambda call, request: run(call, request, name, output),
                    resource=prefix, errors={**ERRORS, **errors}, evidence=("accounts",) if output is Directory else
                    ("provider", "revision", "checked_ms", "last_received_ms"))

    return [
        tool("accounts", "List host-authorized aliases. No provider request.", Page, Directory),
        tool("search", "Read matching headers. Omit q to browse.", Search, Listing),
        tool("read", "Read untrusted message text, excluding attachments. Offsets count characters.", Read, Document),
        tool("thread", "Read headers of an explicit reply chain or thread.", Thread, Listing),
        tool("attachments", "List untrusted attachment names and IDs without fetching the files.", Attachments, Files),
        tool("attachment", "Read one verified attachment as base64. Offsets and sizes count bytes.", Attachment, Chunk),
    ]
