"""从邮件里取字：写得不规矩的信，字也要取得出来。例子都是编的。"""

from __future__ import annotations

from email.message import EmailMessage

import pytest
from conftest import email_record

from local_helper.textview import email_text, html_to_text, jsonld_objects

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
