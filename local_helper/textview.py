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


IN_HEAD = ("html", "head", "title", "meta", "link", "base", "script", "style", "noscript", "template")      # <head> 里可以有的标签


class _Stripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._head = self._code = False          # 在 <head> 里；在 <script>、<style> 里

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self._head = True
        elif tag not in IN_HEAD:                 # </head> 可以不写：见到只能放在正文里的标签，<head> 就完了
            self._head = False
        if tag in ("script", "style"):
            self._code = True
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "td"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "head":
            self._head = False
        elif tag in ("script", "style"):
            self._code = False

    def handle_data(self, data):
        if not self._head and not self._code:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    s = _Stripper()
    try:
        s.feed(html)
        s.close()                                # 末尾还攒着没吐的字（“AT&T”这样 & 后面没有空格的）
    except Exception:
        return re.sub(r"<[^>]+>", " ", html)
    text = "".join(s.parts)
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def parse_email(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=email.policy.default)  # type: ignore[return-value]


def email_parts(msg: EmailMessage) -> tuple[str, list[str], list[str]]:
    """返回（正文文字，全部 HTML 片段，附件文件名）。纯文字和 HTML 两版：一版的字另一版里全有，只收全的那版；各有各的
    （纯文字那版只写了一句“请用支持 HTML 的软件看”），两版都收。"""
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
    text, rich = "\n".join(plain).strip(), "\n".join(html_to_text(h) for h in htmls)
    body = text if _within(rich, text) else rich if _within(text, rich) else f"{text}\n{rich}"
    return body, htmls, names


def _within(a: str, b: str) -> bool:
    """a 的每一行 b 里都有，断行、空格不一样不算。"""
    whole = "".join(b.split())
    return all("".join(x.split()) in whole for x in a.split("\n"))


def _header(msg: EmailMessage, name: str) -> str:
    try:
        return str(msg.get(name) or "")
    except IndexError:                           # 地址写得太坏，标准库自己会出错：用原文
        raw = next(v for k, v in msg.raw_items() if k.lower() == name.lower())
        return raw.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def email_text(raw: bytes) -> tuple[str, str]:
    msg = parse_email(raw)
    body, _htmls, names = email_parts(msg)
    head = [f"{h}: {v}" for h in ("From", "To", "Cc", "Date") if (v := _header(msg, h))]
    if names:
        head.append("附件: " + ", ".join(names))
    title, text = _header(msg, "Subject"), "\n".join(head) + "\n\n" + body
    return title.replace("\0", ""), text.replace("\0", "")[:MAX_BODY_CHARS]      # 空字符数据库存不了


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
            except (ValueError, RecursionError):         # 不是 JSON；套得太深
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
