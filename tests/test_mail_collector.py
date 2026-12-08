"""邮件采集器：文件夹导入走真实接口；IMAP 部分用一个假的邮箱对象。"""

from __future__ import annotations

from conftest import make_eml

from collectors.imap_mail import email_to_record, import_dir, parse_fetch, sync_mailbox

A = make_eml("出票成功通知", "您预订的航班 CA1234 已出票。", message_id="<a@example.com>")
B = make_eml("Your receipt", "Order 5512 total 23.50 GBP", message_id="<b@example.com>")
C = make_eml("周报", "本周完成了三件事。", message_id="<c@example.com>")


def test_email_to_record_is_stable():
    rec, blobs = email_to_record(A, "mail:me@example.com")
    again, _ = email_to_record(A, "mail:me@example.com", received_ms=123)
    assert rec == again                                   # 同一封信，结果完全相同
    assert rec["ext_id"] == "<a@example.com>" and rec["kind"] == "email"
    assert rec["payload"]["subject"] == "出票成功通知"
    sha = rec["blobs"][0]["sha256"]
    assert blobs[sha] == (A, "message/rfc822")


def test_import_dir_twice(env, tmp_path):
    for name, raw in (("a.eml", A), ("sub/b.eml", B)):
        p = tmp_path / "mail" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    assert import_dir(env.w, str(tmp_path / "mail"), "mail:me@example.com") == 2
    assert import_dir(env.w, str(tmp_path / "mail"), "mail:me@example.com") == 0
    env.project()
    hits = env.r.get("/v1/search", q="机票", kind="email", mode="keyword")["results"]
    assert [h["title"] for h in hits] == ["出票成功通知"]


class FakeImap:
    """按 imaplib 的返回格式应答的假邮箱。"""

    def __init__(self, messages: dict[int, bytes], validity: int = 7):
        self.messages, self.validity = messages, validity

    def select(self, mailbox, readonly=False):
        assert readonly is True
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code):
        assert code == "UIDVALIDITY"
        return "UIDVALIDITY", [str(self.validity).encode()]

    def uid(self, command, *args):
        if command == "search":
            start = int(args[1].split()[1].split(":")[0])
            uids = [u for u in sorted(self.messages) if u >= start] or [max(self.messages)]
            return "OK", [" ".join(map(str, uids)).encode()]
        assert command == "fetch"
        data = []
        for n, uid in enumerate(int(u) for u in args[0].split(",")):
            raw = self.messages[uid]
            head = (f'{n + 1} (UID {uid} INTERNALDATE "03-Dec-2026 21:30:00 +0000" '
                    f"BODY[] {{{len(raw)}}}").encode()
            data += [(head, raw), b")"]
        return "OK", data


def test_parse_fetch_handles_uid_after_body():
    data = [(b"1 (BODY[] {5}", b"hello"), b' UID 9 INTERNALDATE "03-Dec-2026 21:30:00 +0000")']
    assert [(u, raw) for u, _t, raw in parse_fetch(data)] == [(9, b"hello")]


def test_imap_sync_resumes_from_server_cursor(env):
    source = "mail:me@example.com"
    imap = FakeImap({1: A, 2: B})
    boxes: dict = {}
    assert sync_mailbox(imap, env.w, source, "INBOX", boxes) == 2
    assert boxes == {"INBOX": {"uidvalidity": 7, "last_uid": 2}}

    # 书签存在服务器上：采集器重启后从服务器取回，接着往下取
    saved = env.w.exchange([source])["sources"][source]["cursor"]["mailboxes"]
    assert saved == boxes
    assert sync_mailbox(imap, env.w, source, "INBOX", dict(saved)) == 0

    imap.messages[3] = C
    resumed = dict(saved)
    assert sync_mailbox(imap, env.w, source, "INBOX", resumed) == 1
    assert resumed["INBOX"]["last_uid"] == 3
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'email'") == 3

    # 文件夹被重建（UIDVALIDITY 变了）：从头再取一遍，但内容相同的信不会重复入库
    imap.validity = 8
    rebuilt = dict(resumed)
    assert sync_mailbox(imap, env.w, source, "INBOX", rebuilt) == 0
    assert rebuilt["INBOX"] == {"uidvalidity": 8, "last_uid": 3}
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'email'") == 3
