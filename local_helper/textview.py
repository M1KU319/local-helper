"""把一条记录变成可搜索的文字。只读 payload 和原始文件，不改任何东西。"""

from __future__ import annotations

import email
import email.policy
import json
import math
import re
from email.headerregistry import HeaderRegistry, UnstructuredHeader
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Callable

from .client import storable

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
        return re.sub(r"<[^<>]++>", " ", html)
    text = "".join(s.parts)
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n(?:[^\S\n]*+\n)++", "\n", text)).strip()


LONG_HEADER = 16_000     # 地址、主题这些头，比这长的不拆（约 400 个收件人）
LONG_PART = 1_000        # 每个附件都带的那几个头（Content-…）：一封信里可以有几万个，一个就不能慢


class Headers(HeaderRegistry):
    """标准库读一个头的那一步。它拆地址、拆参数的几种解析，头长一倍用时四倍，写得怪的还会自己出错（几千个左括号）：
    太长的、出了错的不拆，只解开编码（=?utf-8?b?…?=），一截一截地解；再出错就用原文。一封怪信停不住投影器、采集器，也不整封丢掉。"""

    def __call__(self, name: str, value: str) -> str:
        if len(value) <= (LONG_PART if name.lower().startswith("content-") else LONG_HEADER):
            try:
                return super().__call__(name, value)
            except Exception:  # noqa: BLE001 —— 写坏了的头，email 库什么错都可能抛
                pass
        return "".join(self._decoded(name, value[i:i + LONG_HEADER]) for i in range(0, len(value), LONG_HEADER))

    def _decoded(self, name: str, value: str) -> str:
        try:
            return str(_PLAIN(name, value))
        except Exception:  # noqa: BLE001 —— 同上
            return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


_PLAIN = HeaderRegistry(default_class=UnstructuredHeader, use_default_map=False)
MAIL = email.policy.default.clone(header_factory=Headers())       # 读信都用它（采集器也是）


def parse_email(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=MAIL)  # type: ignore[return-value]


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
    """a 的每一行 b 里都有，断行、空格不一样不算。只看收得进检索的那么长（MAX_BODY_CHARS）。
    两版的先后多半一样：接着上一行往后找，没有再从头找。"""
    whole, at = "".join(b[:MAX_BODY_CHARS].split()), 0
    for x in a[:MAX_BODY_CHARS].split("\n"):
        x = "".join(x.split())
        at = whole.find(x, at)
        if at < 0 and (at := whole.find(x)) < 0:
            return False
    return True


def email_text(raw: bytes) -> tuple[str, str]:
    msg = parse_email(raw)
    body, _htmls, names = email_parts(msg)
    head = [f"{h}: {v}" for h in ("From", "To", "Cc", "Date") if (v := msg.get(h))]
    if names:
        head.append("附件: " + ", ".join(names))
    title, text = str(msg.get("Subject") or ""), "\n".join(head) + "\n\n" + body
    return title.replace("\0", ""), text.replace("\0", "")[:MAX_BODY_CHARS]      # 空字符数据库存不了


class _LdJson(HTMLParser):
    """<script type="application/ld+json"> 到 </script> 之间的原文，一段一个。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []
        self._parts: list[str] | None = None     # 正在这样一段里

    def handle_starttag(self, tag, attrs):
        if tag == "script" and next((v or "" for k, v in attrs if k == "type"), "").strip().lower() == "application/ld+json":
            self._parts = []

    def handle_endtag(self, tag):
        if tag == "script" and self._parts is not None:
            self.found.append("".join(self._parts))
            self._parts = None

    def handle_data(self, data):
        if self._parts is not None:
            self._parts.append(data)


def _not_json(s: str):
    raise ValueError(f"JSON 里没有这个数：{s}")


def _number(s: str) -> float:
    """1e999 这样大到成了无穷的，数据库的 jsonb 存不了，和 NaN 一样不算 JSON。"""
    return x if math.isfinite(x := float(s)) else _not_json(s)


def jsonld_objects(htmls: list[str]) -> list[dict]:
    """取出邮件 HTML 里内嵌的 schema.org 结构化数据（很多订票、订单确认信自带），数据库存得下的样子（storable）。
    @graph 里的各算各的，外面那一层不带着它们。"""
    out: list[dict] = []

    def walk(node):
        if isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            if "@graph" in node:
                walk(node["@graph"])
            if "@type" in node:
                out.append({k: v for k, v in node.items() if k != "@graph"})

    for html in htmls:
        page = _LdJson()
        page.feed(html)
        for text in page.found:
            try:
                walk(storable(json.loads(text, parse_constant=_not_json, parse_float=_number)))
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
