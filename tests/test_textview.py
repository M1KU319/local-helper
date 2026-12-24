"""从邮件里取字：写得不规矩的信，字也要取得出来。例子都是编的。"""

from __future__ import annotations

import json
import signal
from contextlib import contextmanager
from email.message import EmailMessage
from urllib.parse import quote

import pytest
from conftest import email_record

from collectors.imap_mail import email_to_record
from local_helper.projections.name_scan import lines_of
from local_helper.textview import email_parts, email_text, html_to_text, jsonld_objects, parse_email

BODY = "订单 8821 周五送到"


@pytest.mark.parametrize("html", [
    f"<html><head><title>x</title></head><body><p>{BODY}</p></body></html>",
    f"<html><head><title>x</title><body><p>{BODY}</p></body></html>",                        # 不写 </head>：HTML 里合法
    f"<html><head><meta charset=utf-8><style>p{{color:red}}</style><div>{BODY}</div></html>",   # <body> 也不写
    f"<html><head><base href=x><link rel=x><script>var a = '<p>';</script></head><p>{BODY}</p>",
    f"<html><head></head><body><header></header><p>{BODY}</p></body></html>"])
def test_the_body_is_read_whether_or_not_the_head_is_closed(html):
    assert html_to_text(html) == BODY


def test_the_last_words_are_not_lost():
    assert html_to_text("<p>发件人</p>AT&T") == "发件人AT&T"


def mail(plain: str, html: str | None) -> bytes:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"], m["Cc"] = "预约确认", "诊所 <a@example.com>", "b@example.com", "王芳 <c@example.com>"
    m.set_content(plain)
    if html is not None:
        m.add_alternative(html, subtype="html")
    return m.as_bytes()


@pytest.mark.parametrize("plain, html, body", [
    ("请用支持 HTML 的邮件软件查看。", "<p>周五 14:30 在二楼</p>", "请用支持 HTML 的邮件软件查看。\n周五 14:30 在二楼"),     # 各有各的：都收
    ("周五 14:30\n在二楼，带上病历本。", "<p>周五 14:30 在二楼，<b>带上</b>病历本。</p>", "周五 14:30\n在二楼，带上病历本。"),     # 只是断行不一样：收一份
    ("周五见。", "<p>周五见。</p><p>地址：二楼</p>", "周五见。\n地址：二楼"),                                              # 一份里全有：收那份
    ("周五 14:30 在二楼", None, "周五 14:30 在二楼"), ("", "<p>周五 14:30 在二楼</p>", "周五 14:30 在二楼")])
def test_both_versions_of_a_mail_are_read(plain, html, body):
    title, text = email_text(mail(plain, html))
    assert title == "预约确认" and text.split("\n\n", 1)[1] == body
    assert text.split("\n\n", 1)[0].split("\n")[:3] == ["From: 诊所 <a@example.com>", "To: b@example.com", "Cc: 王芳 <c@example.com>"]


@pytest.mark.parametrize("head", [b"From: \t)\xe4;', : @", b"From: ,,\t: .b@", b"Subject: a\x00b"], ids=["bad-address", "empty-addresses", "nul"])
def test_a_badly_written_mail_is_still_found(env, head):
    """发件人写坏了、夹着空字符：信照样进检索，不整封丢掉。"""
    rec, blobs = email_record(env.w, head + b"\n\nparcel 8821\x00 is at the front desk")
    env.w.upload([rec], blobs)
    env.project()
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0
    assert [r["kind"] for r in env.r.get("/v1/search", q="8821")["results"]] == ["email"]


def test_a_mail_with_endless_brackets_is_only_a_mail():
    """内嵌的结构化数据套了几万层：不要它，别的照收。"""
    ld = '<script type="application/ld+json">%s</script>'
    assert jsonld_objects([ld % ("[" * 100_000), ld % '{"@type": "Order", "orderNumber": "8821"}']) == [{"@type": "Order", "orderNumber": "8821"}]
    deep = "[" * 60_000 + "]" * 60_000
    assert jsonld_objects([ld % deep]) == []


# ───────────── 一封怪信用多久：只和它多长有关 ─────────────

LD = '<script type="application/ld+json">%s</script>'
ORDER = {"@type": "Order", "orderNumber": "8821"}


@contextmanager
def within(seconds: float):
    """里面的在这么多秒（只算这个进程自己用的）以内做完。没做完当场打断：长度翻倍、用时翻八倍的那种，等不到它自己停。"""
    def late(*_):
        raise AssertionError(f"{seconds} 秒还没做完")
    was = signal.signal(signal.SIGVTALRM, late)
    signal.setitimer(signal.ITIMER_VIRTUAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)
        signal.signal(signal.SIGVTALRM, was)


@pytest.mark.parametrize("unit", ['<script type="application/ld+json" ', "<script ", '<script type="application/ld+json">', "</script ", LD % "{", "<script type=",
                                  '<script type="', "<!--<script ", "<script/"])
def test_a_page_of_endless_script_tags_is_read_at_once(unit):
    with within(1):
        assert jsonld_objects(["<p>促销</p>" + unit * (700_000 // len(unit))]) == []


@pytest.mark.parametrize("tag", [
    '<script type="application/ld+json">', "<script type='application/ld+json'>", "<script type=application/ld+json>", "<SCRIPT TYPE = 'Application/LD+JSON' >",
    '<script\n  id="a" data-x="1 > 0"\n  type="application/ld+json"\n async>', '<script type=" application/ld+json ">'])
def test_embedded_data_is_found_however_its_tag_is_written(tag):
    page = "<html><head>%s</head><body><p>x</p>%s<script>var a = 1 < 2;</script></body></html>"
    first = tag + '\n{"@type": "Order", "orderNumber": "8821", "note": "<b>1 &amp; 2</b>"}\n</script>'
    second = tag + '[{"@type": "Event", "name": "a"}, {"x": 1}]</SCRIPT >'
    assert jsonld_objects([page % (first, second)]) == [{**ORDER, "note": "<b>1 &amp; 2</b>"}, {"@type": "Event", "name": "a"}]


@pytest.mark.parametrize("html", [
    '<script type="text/javascript">{"@type": "Order"}</script>', '<script>{"@type": "Order"}</script>', '<p type="application/ld+json">{"@type": "Order"}</p>',
    '<script type="application/ld+json">{"@type": "Order"}', LD % "", LD % "{'@type': 1}"])
def test_other_scripts_are_not_embedded_data(html):
    assert jsonld_objects([html]) == []


def test_a_graph_is_taken_apart_once():
    """@graph 里的各算各的；外面那一层自己也是一样东西的，不把里面的再抄一遍：套上几百层，抄出来就是信的几百倍。"""
    node = {"@type": "Order", "orderNumber": "0"}
    for n in range(1, 4):
        node = {"@type": "Order", "orderNumber": str(n), "@graph": [node]}
    assert jsonld_objects([LD % json.dumps(node)]) == [{"@type": "Order", "orderNumber": str(n)} for n in range(4)]


HEADERS = ("To", "Subject", "Date", "Message-ID", "Content-Type", "Content-Disposition", "Content-Transfer-Encoding")


@pytest.mark.parametrize("unit", ['"a', "\\", "a ", ",", ";", "(", " (", "a;b=c;", "[", "<", "=?utf-8?q?a", "=?utf-8?b?5byg?= ", '=?utf-8?b?5byg?= <a@b.c>, '])
def test_an_endless_header_is_read_at_once(unit):
    """标准库拆地址、拆参数的那几种解析，头长一倍，用时四倍：太长的不拆。"""
    for name in HEADERS:
        raw = f"From: a@example.com\r\n{name}: {unit * (300_000 // len(unit))}\r\n\r\n包裹 8821".encode()
        with within(4):
            text = email_text(raw)[1]
        assert "a@example.com" in text
        with within(4):
            assert email_to_record(raw, "mail:x")[0]["payload"]["from"] == "a@example.com"


def test_a_mail_of_many_odd_parts_is_read_at_once():
    part = "--b\r\nContent-Type: text/plain; " + ";" * 960 + "\r\n\r\n8821\r\n"
    raw = ("Subject: a\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n" + part * 300 + "--b--\r\n").encode()
    with within(6):
        assert email_text(raw)[1].count("8821") == 300


@pytest.mark.parametrize("head, shown", [
    ("To: " + "(" * 3000, "To: ((("), ("To: 张三 " + "(" * 3000, "To: 张三 ((("), ("Cc: " + "=?utf-8?b?5byg5LiJ?= <a@example.com>, " * 1000, "Cc: 张三 <a@example.com>, 张三")])
def test_a_header_too_odd_to_take_apart_is_still_read(env, head, shown):
    """拆不开的、太长的地址：编码照样解开，整封信照样搜得到。"""
    rec, blobs = email_record(env.w, f"From: a@example.com\r\nSubject: 8821\r\n{head}\r\n\r\n独角兽打折季".encode())
    env.w.upload([rec], blobs)
    env.project()
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0
    assert [r["kind"] for r in env.r.get("/v1/search", q="独角兽")["results"]] == ["email"]
    assert shown in email_text(next(iter(blobs.values()))[0])[1]


def test_an_attachment_name_in_a_long_header_is_still_read():
    name = "合同" * 80 + ".pdf"
    long = "attachment; x=" + "a" * 1200 + "; filename*=utf-8''" + quote(name)
    coded = "attachment; x=" + "a" * 1200 + "; filename=\"=?utf-8?b?5byg5LiJLnBkZg==?=\""
    for value, want in ((long, name), (coded, "张三.pdf")):
        raw = f"Subject: a\r\nContent-Type: application/pdf\r\nContent-Disposition: {value}\r\n\r\nx".encode()
        assert email_parts(parse_email(raw))[2] == [want]


def test_two_versions_of_a_long_mail_are_compared_at_once():
    """纯文字、HTML 两版各几万行，行的先后还不一样。"""
    lines = [f"{i:x}" for i in range(200_000)]
    with within(6):
        body = email_text(mail("\n".join(lines), "<br>".join(reversed(lines))))[1]
    assert body.split("\n\n", 1)[1].startswith("0\n1\n2\n")


def test_lines_to_scan_for_names_are_cut_at_once():
    with within(2):
        assert len(lines_of("ﷺ" * 100_000)) >= 1              # 一个字规范化以后是十八个字，整整一行没有句号


def test_embedded_data_the_database_cannot_hold(env):
    """空字符、落单的半个字：去掉、换掉，事件照记。NaN、大到成了无穷的数：不是 JSON，不要那一段，同一封信里别的照记。"""
    odd = r'{"@type": "Order", "orderNumber": "88\u000021", "name": "\ud800x", "n": 1.5}'
    page = "".join(LD % x for x in ('{"@type": "Order", "orderNumber": "1", "price": NaN}', '{"@type": "Order", "orderNumber": "2", "price": 1e999}', odd))
    rec, blobs = email_record(env.w, mail("x", page))
    env.w.upload([rec], blobs)
    env.project()
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0
    with env.pool.connection() as conn:
        rows = conn.execute("SELECT identifiers, data FROM events").fetchall()
    assert [(r["identifiers"], r["data"]) for r in rows] == [(["8821"], {"@type": "Order", "orderNumber": "8821", "name": "\ufffdx", "n": 1.5})]
