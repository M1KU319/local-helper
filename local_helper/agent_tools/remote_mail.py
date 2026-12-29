"""Read-only Gmail capabilities installed by a trusted host, independently of the archive."""
from __future__ import annotations

from dataclasses import dataclass, field
from email.message import EmailMessage

from ..contracts import Conflict
from ..mail_protocol import Part, register
from ..textview import MAIL
from ..tool_schema import Binding, Tool, digest
from . import gmail


@dataclass(frozen=True)
class Account:
    id: str
    owner: str
    scopes: frozenset[str]
    gmail: gmail.Gmail = field(repr=False)
    version: str = "1"
    restricted: bool = True
    provider = "gmail"

    def __post_init__(self):
        if (not self.id or len(self.id) > 1024 or not self.owner or not self.version
                or type(self.restricted) is not bool or not isinstance(self.scopes, frozenset)
                or not isinstance(self.gmail, gmail.Gmail)):
            raise ValueError("invalid remote mailbox binding")

    def binding(self, tool):
        version = digest([self.owner, self.version, sorted(self.scopes), self.restricted, self.gmail.address])
        return Binding("gmail:" + self.id, tool, version, to=gmail.API)


class _Remote:
    def __init__(self, call, account, binding, check):
        self.api = account.gmail
        self.call, self.binding, self.check = call, binding, check

    def before(self):
        self.check()
        self.call.outbound(self.binding)
        self.check()
        return self.call.remaining()

    def snapshot(self, request):
        identifier = getattr(request, "id", None) or getattr(request, "thread_id", None)
        if identifier:
            gmail.identifier(identifier, request=True)
        return self.api.profile(self.before), None

    def search(self, request, marker):
        return self.api.search(self.before, request.q, request.limit, marker)

    def thread(self, anchor):
        return self.api.thread(self.before, anchor)

    def message(self, key):
        return self.api.message(self.before, key)

    def part(self, message_id, part):
        gmail.require(isinstance(part, dict) and isinstance(part.get("mimeType"), str))
        headers, mime = gmail.headers(part), part["mimeType"].lower()
        meta = EmailMessage(policy=MAIL)
        try:
            meta["Content-Type"] = headers.get("content-type", mime)
            if "content-disposition" in headers:
                meta["Content-Disposition"] = headers["content-disposition"]
        except ValueError:
            raise Conflict("mail_bad_response", retryable=False) from None
        gmail.require(meta.get_content_type() == mime and isinstance(part.get("filename", ""), str))
        if part.get("filename"):
            meta.set_param("name", part["filename"])
        children, value = part.get("parts"), part.get("body")
        gmail.require(children is None or isinstance(children, list))
        gmail.require(isinstance(value, dict) and type(value.get("size")) is int and value["size"] >= 0)

        def read():
            if "data" not in value and "attachmentId" not in value:
                raise Conflict("mail_unsupported_part", retryable=False)
            return self.api.attachment(self.before, message_id, value)
        if "attachmentId" in value:
            gmail.identifier(value["attachmentId"])
        return Part(meta, children, read, value["size"], value.get("attachmentId"), lambda: gmail.decode(value))


ERRORS = {
    "mail_timeout": "The provider timed out.",
    "mail_bad_response": "The provider's identity, content or attachment evidence was inconsistent.",
    "mail_request_too_long": "The SDK cannot send this request as a GET. Review the query.",
}


def _delivered(call, name, request, result, accounts):
    version = digest(result.revision) if hasattr(result, "revision") else None
    call.record([(a.binding(name).fingerprint, version) for a in accounts])


def tools(accounts) -> list[Tool]:
    return register("gmail", accounts, Account, _Remote, errors=ERRORS, delivered=_delivered)
