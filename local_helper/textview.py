"""把一条记录变成可搜索的文字。只读 payload 和原始文件，不改任何东西。"""

from __future__ import annotations

import email
import email.policy
import json
import re
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Callable

TEXT_FIELDS = ("text", "body", "ocr_text", "content", "summary", "note", "transcript", "url")
TITLE_FIELDS = ("title", "subject", "name")
MAX_BODY_CHARS = 400_000


class _Stripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "td"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    s = _Stripper()
    try:
        s.feed(html)
    except Exception:
        return re.sub(r"<[^>]+>", " ", html)
    text = "".join(s.parts)
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def parse_email(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=email.policy.default)  # type: ignore[return-value]


def email_parts(msg: EmailMessage) -> tuple[str, list[str], list[str]]:
    """返回（正文文字，全部 HTML 片段，附件文件名）。"""
    plain: list[str] = []
    htmls: list[str] = []
    names: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        fname = part.get_filename()
        if fname:
            names.append(fname)
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html") or (fname and part.get_content_disposition() == "attachment"):
            continue
        try:
            content = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if not isinstance(content, str):
            continue
        (plain if ctype == "text/plain" else htmls).append(content)
    body = "\n".join(plain).strip() or "\n".join(html_to_text(h) for h in htmls)
    return body, htmls, names


def email_text(raw: bytes) -> tuple[str, str]:
    msg = parse_email(raw)
    body, _htmls, names = email_parts(msg)
    head = [f"{h}: {msg.get(h)}" for h in ("From", "To", "Date") if msg.get(h)]
    if names:
        head.append("附件: " + ", ".join(names))
    return str(msg.get("Subject") or ""), ("\n".join(head) + "\n\n" + body)[:MAX_BODY_CHARS]


_LD_RE = re.compile(
    r"<script[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)


def jsonld_objects(htmls: list[str]) -> list[dict]:
    """取出邮件 HTML 里内嵌的 schema.org 结构化数据（很多订票、订单确认信自带）。"""
    out: list[dict] = []

    def walk(node):
        if isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            if "@graph" in node:
                walk(node["@graph"])
            if "@type" in node:
                out.append(node)

    for html in htmls:
        for m in _LD_RE.finditer(html):
            try:
                walk(json.loads(m.group(1).strip()))
            except (json.JSONDecodeError, ValueError):
                continue
    return out


def text_of(rec: dict, get_blob: Callable[[str], bytes]) -> tuple[str, str] | None:
    """返回（标题，正文）；这条记录没有可搜索的文字就返回 None。"""
    payload = rec["payload"] or {}
    if rec["kind"] == "email":
        raw_sha = next((b["sha256"] for b in rec.get("blobs", []) if b["role"] == "original"), None)
        if raw_sha:
            return email_text(get_blob(raw_sha))

    title = next((str(payload[k]) for k in TITLE_FIELDS if payload.get(k)), "")
    parts = [str(payload[k]) for k in TEXT_FIELDS if payload.get(k)]
    for k in ("app", "sender", "from", "to", "merchant", "place"):
        if isinstance(payload.get(k), str) and payload[k]:
            parts.append(f"{k}: {payload[k]}")
    if rec["kind"] == "calendar.event":           # 手机日历：参与人、组织者的名字在嵌套的对象里
        for label, people in (("组织者", [payload.get("organizer")]), ("参与人", payload.get("attendees"))):
            names = [x["name"] for x in (people if isinstance(people, list) else []) if isinstance(x, dict) and isinstance(x.get("name"), str) and x["name"]]
            if names:
                parts.append(f"{label}：{'、'.join(dict.fromkeys(names))}")
    if not title and not parts:
        return None
    return title, "\n".join(parts)[:MAX_BODY_CHARS]
