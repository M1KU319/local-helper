"""Read-only adapter for a host's Google API Python client (Gmail v1).

Inject the SDK Resource and a factory for its deadline-bound, read-only authorized
HTTP object. This module never discovers credentials or starts an OAuth flow.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Callable, Protocol

from ..contracts import Conflict

API = "https://gmail.googleapis.com/gmail/v1/users/"
HEADERS = ("Message-ID", "From", "To", "Cc", "Subject")


class HttpRequest(Protocol):
    method: str
    uri: str

    def execute(self, *, http, num_retries: int): ...


class Resource(Protocol):
    def users(self): ...


def require(condition):
    if not condition:
        raise Conflict("mail_bad_response", retryable=False)


def identifier(value, *, request=False):
    # IDs are path components. Tokens and search strings only go into query parameters.
    if (not isinstance(value, str) or not 1 <= len(value) <= 1024 or not value.isascii()
            or not all(c.isalnum() or c in "_-" for c in value)):
        raise Conflict("mail_invalid_id" if request else "mail_bad_response", retryable=False)
    return value


def headers(part):
    values = part.get("headers", [])
    require(isinstance(values, list))
    out = {}
    for h in values:
        require(isinstance(h, dict) and isinstance(h.get("name"), str) and isinstance(h.get("value"), str))
        key = h["name"].lower()
        if key in ("message-id", "from", "to", "cc", "subject", "content-type", "content-disposition"):
            require(key not in out)
            out[key] = h["value"]
    return out


def header(message, *, expected_id=None, thread=None):
    require(isinstance(message, dict) and isinstance(message.get("payload"), dict))
    mid, tid = identifier(message.get("id")), identifier(message.get("threadId"))
    require((not expected_id or mid == expected_id) and (not thread or tid == thread))
    date = message.get("internalDate")
    require(isinstance(date, str) and date.isascii() and date.isdigit() and len(date) <= 19 and int(date) < 2**63)
    h = headers(message["payload"])
    return dict(id=mid, thread_id=tid, date_ms=int(date), time_source="internalDate", message_id=h.get("message-id"),
                sender=h.get("from"), to=h.get("to"), cc=h.get("cc"), subject=h.get("subject"))


def decode(body):
    """Body.size is the original byte count, not the length of the base64url string."""
    require(isinstance(body, dict) and type(body.get("size")) is int and body["size"] >= 0)
    data = body.get("data", "")
    require(isinstance(data, str) and data.isascii() and "+" not in data and "/" not in data)
    try:
        decoded = base64.b64decode(data + "=" * (-len(data) % 4), altchars=b"-_", validate=True)
    except ValueError:
        raise Conflict("mail_bad_response", retryable=False) from None
    require(len(decoded) == body["size"])
    return decoded


@dataclass(frozen=True)
class Gmail:
    address: str = field(repr=False)
    service: Resource = field(repr=False)
    http: Callable[[float], object] = field(repr=False)

    def __post_init__(self):
        if self.address.count("@") != 1 or not all(self.address.split("@")):
            raise ValueError("host must pin a Gmail address")

    def _get(self, before, sdk_call: HttpRequest):
        require(sdk_call.method == "GET" and sdk_call.uri.startswith(API))
        # HttpRequest.execute can otherwise convert a long GET into a POST with an override.
        if len(sdk_call.uri) > 2048:
            raise Conflict("mail_request_too_long", retryable=False)
        timeout = before()  # Live account, outbound grant, cancellation and remaining time.
        if timeout <= 0:
            raise Conflict("mail_timeout")
        try:
            obj = sdk_call.execute(http=self.http(min(15.0, timeout)), num_retries=0)
        except TimeoutError:
            raise Conflict("mail_timeout") from None
        except ValueError:
            raise Conflict("mail_bad_response", retryable=False) from None
        except Exception as exc:
            # googleapiclient.errors.HttpError. Never surface URLs, bodies or tokens.
            code = getattr(exc, "status_code", None)
            if code in (401, 403):
                raise Conflict("mail_unauthorized", retryable=False) from None
            if code == 404:
                raise Conflict("mail_not_found", retryable=False) from None
            retry = isinstance(exc, OSError) or isinstance(code, int) and (code == 429 or code >= 500)
            raise Conflict("mail_unavailable", retryable=retry) from None
        require(isinstance(obj, dict) and "error" not in obj)
        return obj

    def profile(self, before):
        obj = self._get(before, self.service.users().getProfile(userId="me"))
        if obj.get("emailAddress") != self.address:
            raise Conflict("mail_unauthorized", retryable=False)
        history = obj.get("historyId")
        require(isinstance(history, str) and history.isascii() and history.isdigit() and len(history) <= 20)
        return history

    def message(self, before, mid):
        obj = self._get(before, self.service.users().messages().get(
            userId=self.address, id=identifier(mid, request=True), format="full"))
        return header(obj, expected_id=mid), obj["payload"]

    def search(self, before, query, limit, cursor):
        params = {"maxResults": limit}
        if query is not None:
            params["q"] = query
        if cursor is not None:
            params["pageToken"] = cursor
        messages = self.service.users().messages()
        obj = self._get(before, messages.list(userId=self.address, **params))
        token = obj.get("nextPageToken")
        require(token is None or (isinstance(token, str) and token.isascii() and 0 < len(token) <= 2048 and token != cursor))
        refs = obj.get("messages", [])
        require(isinstance(refs, list) and len(refs) <= limit)
        result, seen = [], set()
        for ref in refs:
            require(isinstance(ref, dict))
            mid, tid = identifier(ref.get("id")), identifier(ref.get("threadId"))
            require(mid not in seen)
            seen.add(mid)
            row = self._get(before, messages.get(userId=self.address, id=mid, format="metadata",
                                                  metadataHeaders=list(HEADERS)))
            result.append(header(row, expected_id=mid, thread=tid))
        return result, token

    def thread(self, before, tid):
        obj = self._get(before, self.service.users().threads().get(
            userId=self.address, id=identifier(tid, request=True), format="metadata", metadataHeaders=list(HEADERS)))
        require(obj.get("id") == tid and isinstance(obj.get("messages"), list) and obj["messages"])
        rows = [header(item, thread=tid) for item in obj["messages"]]
        require(len({row["id"] for row in rows}) == len(rows))
        return rows

    def attachment(self, before, mid, body):
        if "attachmentId" not in body:
            return decode(body)
        attachment = identifier(body["attachmentId"])
        obj = self._get(before, self.service.users().messages().attachments().get(
            userId=self.address, messageId=identifier(mid, request=True), id=attachment))
        require(obj.get("size") == body.get("size"))
        return decode(obj)
