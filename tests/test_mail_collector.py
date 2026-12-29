"""邮件采集器：文件夹导入走真实接口；IMAP 部分用一个假的邮箱对象。"""

from __future__ import annotations

import hashlib
import imaplib
import json
import os
import ssl
from datetime import timedelta

import httpx
import pytest
from conftest import make_eml, ms

from collectors import imap_mail
from collectors.imap_mail import email_to_record, import_dir, parse_fetch, run_imap, sync_mailbox
from local_helper import authorization, erase
from local_helper.client import Client, UploadError
from local_helper.erase import Scope

A = make_eml("出票成功通知", "您预订的航班 CA1234 已出票。", message_id="<a@example.com>")
B = make_eml("Your receipt", "Order 5512 total 23.50 GBP", message_id="<b@example.com>")
C = make_eml("周报", "本周完成了三件事。", message_id="<c@example.com>")


def test_email_to_record_is_stable():
    rec, blobs = email_to_record(A, "mail:me@example.com")
    # 同一封信，从哪个文件夹、哪个文件来都一样：邮箱记的收到时间、文件的时间不算
    assert email_to_record(A, "mail:me@example.com", 123)[0] == email_to_record(A, "mail:me@example.com", 123, "file")[0] == rec
    assert rec["ext_id"] == hashlib.sha256(A).hexdigest() and rec["kind"] == "email"
    assert rec["payload"]["message_id"] == "<a@example.com>"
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


def test_another_mail_with_the_same_message_id_covers_nothing(env):
    """两封不同的信用了同一个 Message-ID（通知系统重复用编号，别人照抄编号发一封）：各是一条，都搜得到。"""
    copy = make_eml("改签通知", "改签到 1 月 5 日，点链接确认。", message_id="<a@example.com>")
    assert sync_mailbox(FakeImap({1: A, 2: copy}), env.w, "mail:me@example.com", "INBOX", {}) == 2
    env.project()
    for q, title in (("CA1234", "出票成功通知"), ("改签", "改签通知")):
        hits = env.r.get("/v1/search", q=q, kind="email", mode="keyword")["results"]
        assert [h["title"] for h in hits] == [title]


class FakeImap:
    """按 imaplib 的返回格式应答的假邮箱。messages：UID → 原信；dates：UID → INTERNALDATE（None 是不给）。"""

    def __init__(self, messages: dict[int, bytes], validity: int = 7):
        self.messages, self.validity = messages, validity
        self.dates: dict[int, str | None] = {}
        self.no_uid_once: set[int] = set()        # 第一次取时，回答里这一封不带 UID
        self.no_uid: set[int] = set()             # 每一次的回答里都不带
        self.expunge_on_fetch: set[int] = set()   # 取的时候别的设备正好删了
        self.unreadable: set[int] = set()         # 还在，取的时候回答里没有它
        self.refused: set[int] = set()            # 要的里面有它就整条回 NO
        self.kills: set[int] = set()              # 要的里面有它，服务器就断开
        self.search_no = self.search_lines = self.dead = False
        self.asked: list[tuple[str, list[int] | str]] = []

    def select(self, mailbox, readonly=False):
        assert readonly is True
        mailbox.encode("ascii")                   # imaplib 只收 ASCII
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code):
        assert code == "UIDVALIDITY"
        return "UIDVALIDITY", [str(self.validity).encode()]

    def noop(self):
        if self.dead:
            raise imaplib.IMAP4.abort("socket error: EOF")

    def reopen(self):
        self.dead = False

    def uid(self, command, *args):
        assert not self.dead
        if command == "search":
            if self.search_no:
                return "NO", [b"[SERVERBUG] Internal error occurred"]
            wanted, have = args[1].removeprefix("UID "), sorted(self.messages)
            self.asked.append(("search", wanted))
            if wanted.endswith(":*"):
                uids = [u for u in have if u >= int(wanted[:-2])] or have[-1:]
            else:
                uids = [u for u in have if str(u) in wanted.split(",")]
            return "OK", [str(u).encode() for u in uids] if self.search_lines else [" ".join(map(str, uids)).encode()]
        assert command == "fetch"
        wanted = [int(u) for u in args[0].split(",")]
        self.asked.append(("fetch", wanted))
        if self.kills & set(wanted):
            self.dead = True
            raise imaplib.IMAP4.abort("command: UID => socket error: EOF")
        for uid in self.expunge_on_fetch & set(wanted):
            self.messages.pop(uid, None)
        if self.refused & set(wanted):
            return "NO", [b"[OVERQUOTA] Some messages could not be fetched"]
        data = []
        for n, uid in enumerate(wanted):
            if uid not in self.messages or uid in self.unreadable:
                continue
            raw, date = self.messages[uid], self.dates.get(uid, "03-Dec-2026 21:30:00 +0000")
            head = "" if uid in self.no_uid_once | self.no_uid else f"UID {uid} "
            head += f'INTERNALDATE "{date}" ' if date else ""
            self.no_uid_once -= {uid}
            data += [(f"{n + 1} ({head}BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        return "OK", data or [None]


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


@pytest.mark.parametrize("other", ["03-Dec-2026 21:40:00 +0000", "03-Dec-2026 21:20:00 +0000", "03-Dec-2026 21:30:00 +0000"])
def test_reading_the_folders_again_changes_nothing(env, other):
    """两个文件夹里字节一样的（B）是一条，多了一行头的（A）各是一条。文件夹重建了、从头再取两遍，一条不多，当前版不变。"""
    inbox, archive = FakeImap({1: A, 2: B}), FakeImap({1: b"X-Folder: archive\r\n" + A, 2: B})
    archive.dates = {1: other, 2: other}

    def look():
        with env.pool.connection() as conn:
            return conn.execute("SELECT ext_id, payload->>'message_id' AS mid, seq, t_captured FROM records WHERE kind = 'email' ORDER BY ext_id, t_captured DESC, seq DESC").fetchall()
    boxes: dict = {}

    def both(validity: int) -> int:
        inbox.validity = archive.validity = validity
        return sum(sync_mailbox(m, env.w, SOURCE, name, boxes) for m, name in ((inbox, "INBOX"), (archive, "Archive")))
    both(7)
    before = look()
    assert sorted(r["mid"] for r in before) == ["<a@example.com>", "<a@example.com>", "<b@example.com>"]
    assert len({r["ext_id"] for r in before}) == 3
    assert both(8) == both(9) == 0 and look() == before


# ───────────── 书签只走到有着落的地方 ─────────────

SOURCE = "mail:me@example.com"
D = make_eml("合同", "附件是签好的合同。", message_id="<d@example.com>")


def subjects(env) -> list[str]:
    with env.pool.connection() as conn:
        return [r["s"] for r in conn.execute("SELECT payload->>'subject' AS s FROM records WHERE kind = 'email' ORDER BY s")]


def saved(env) -> dict:
    """书签以服务器上存着的为准：采集器随时可能重启。"""
    return env.w.exchange([SOURCE])["sources"][SOURCE]["cursor"]["mailboxes"]


def stuck(env, what: str = "stuck") -> str:
    """local-helper status 里这个来源没取成的（stuck）、丢了的（lost）。"""
    return json.dumps(next(s for s in env.r.status()["sources"] if s["source_id"] == SOURCE)[what], ensure_ascii=False)


def test_answer_without_a_uid_is_asked_again(env):
    """要了 8、9，第一次的回答里 8 那一封没带 UID：单独再要一次。书签走到 9 时两封都在总账里。"""
    imap = FakeImap({8: A, 9: B})
    imap.no_uid_once = {8}
    boxes: dict = {}
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 2
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 9}}
    assert len(subjects(env)) == 2


def test_mail_deleted_while_fetching(env):
    """要的时候别的设备正好把 8 删了：问过确实不在了，就算有着落。UID 本来就不连续，不去找 1–7。"""
    imap = FakeImap({8: A, 9: B})
    imap.expunge_on_fetch = {8}
    boxes: dict = {}
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 1
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 9}} and stuck(env) == "[]"
    assert not [c for c in imap.asked if c[0] == "fetch" and set(c[1]) & set(range(1, 8))]


def test_mail_that_cannot_be_fetched_blocks_nobody_and_is_not_lost(env):
    """8 还在邮箱里、就是取不出来：书签停在它前面，9、10 照收、不重复取；看得见是哪一封；哪天取得到了马上补上。"""
    imap = FakeImap({7: C, 8: A, 9: B, 10: D})
    imap.unreadable = {8}
    boxes: dict = {}
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 3
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 7
    assert "8" in stuck(env) and "INBOX" in stuck(env)

    imap.asked.clear()
    imap.messages[12] = make_eml("新来的", "x", message_id="<e@example.com>")
    boxes = saved(env)
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 1
    assert {u for c in imap.asked if c[0] == "fetch" for u in c[1]} == {8, 12}
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 7

    imap.unreadable = set()
    boxes = saved(env)
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 1
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 12}}
    assert stuck(env) == "[]" and len(subjects(env)) == 5


def test_reason_never_quotes_the_mail(env, caplog):
    """服务器给了信、就是不说是哪一封：不敢认。状态和日志里写为什么，不抄信的内容。"""
    imap = FakeImap({8: A, 9: B})
    imap.no_uid = {8}
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", {}) == 1
    assert "8" in stuck(env)
    for text in (stuck(env), caplog.text):
        assert "Subject" not in text and "a@example.com" not in text


def test_an_error_that_quotes_the_mail_is_told_by_its_place(env, caplog, monkeypatch):
    """出的错里抄着信（imaplib 把看不懂的那一行整个写进去，读信的错带着那个头）：书签、状态、日志里只写是哪种错、在哪一行。"""
    imap, uid, read = FakeImap({1: A, 2: B, 3: C}), FakeImap.uid, imap_mail.email_to_record

    def garbled(self, command, *args):
        if command == "fetch" and "2" in args[0].split(","):
            raise imaplib.IMAP4.abort(f"unexpected response: {B!r}")
        return uid(self, command, *args)

    def unreadable(raw, *args):
        if raw == C:
            raise ValueError(f"认不出的信头：{raw!r}")
        return read(raw, *args)
    monkeypatch.setattr(FakeImap, "uid", garbled)
    monkeypatch.setattr(imap_mail, "email_to_record", unreadable)
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", {}) == 1
    for text in (stuck(env), caplog.text):
        assert "abort（" in text and "ValueError（" in text and "test_mail_collector.py" in text
        assert "Subject" not in text and "@example.com" not in text


def test_unfetchable_mail_that_is_deleted_or_renumbered_leaves_the_list(env):
    imap = FakeImap({8: A, 9: B})
    imap.unreadable = {8}
    sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {})
    assert boxes["INBOX"]["last_uid"] == 7
    # 文件夹重建了：以前的 UID 全作废，没取成的那张单子也作废，从头取
    imap.validity, imap.messages, imap.unreadable = 8, {1: A, 2: B}, set()
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 1
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 8, "last_uid": 2}}

    imap.messages |= {3: C, 4: D}
    imap.unreadable = {3}
    sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes)
    assert boxes["INBOX"]["last_uid"] == 2
    del imap.messages[3]                                  # 他自己删了：没收成，说一声
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 0
    lost = boxes["INBOX"].pop("lost")
    assert boxes == {"INBOX": {"uidvalidity": 8, "last_uid": 4}} and stuck(env) == "[]"
    assert (lost["n"], lost["last"]) == (1, 3) and "INBOX 丢了 1 个，最后一个是第 3 个" in stuck(env, "lost")
    # 文件夹再重建，丢过的还记着
    imap.validity = 9
    boxes = saved(env)
    sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes)
    assert boxes["INBOX"]["uidvalidity"] == 9 and boxes["INBOX"]["lost"] == lost


def test_one_refused_mail_in_a_group(env):
    """有的服务器一批里有一封坏的就整批回 NO：一封一封取，坏的留着，别的照收。"""
    imap = FakeImap({1: A, 2: B, 3: C})
    imap.refused = {2}
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {}) == 2
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 1 and "2" in stuck(env)


def test_server_that_refuses_everything_moves_no_bookmark(env):
    """一封都取不出来：是服务器那边不行，不是信坏。书签不动，好了从原来的地方接着来。"""
    imap = FakeImap({u: make_eml(f"第 {u} 封", "x", message_id=f"<{u}@example.com>") for u in range(1, 200)})
    sync_mailbox(FakeImap({1: imap.messages[1]}), env.w, SOURCE, "INBOX", boxes := {})
    before = saved(env)
    imap.refused = set(imap.messages)
    with pytest.raises(Exception, match="OVERQUOTA"):
        sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes)
    down = boxes["INBOX"]["down"]
    assert boxes == saved(env) == {"INBOX": {**before["INBOX"], "down": down}} and down["from"] == 2
    assert "INBOX 从第 2 个起停住了" in stuck(env) and "OVERQUOTA" in stuck(env)
    asked = {u for what, uids in imap.asked if what == "fetch" for u in uids}
    assert asked == {*range(2, 102), *range(184, 200)}      # 五页，再看最后一页：不把几万封都敲一遍
    imap.refused = set()
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 198
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 199}}


def test_many_bad_mails_in_a_row_are_passed_once_a_later_one_works(env):
    """连着一整页都取不出来，后面的取得出来：是它们自己坏了，照样一封一封记下来，不挡后面的。"""
    imap = FakeImap({u: make_eml(f"第 {u} 封", "x", message_id=f"<{u}@example.com>") for u in range(1, 51)})
    imap.unreadable = set(range(1, 31))
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {}) == 20
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 0 and boxes["INBOX"]["ahead"] == 50
    assert set(boxes["INBOX"]["stuck"]) == {str(u) for u in range(1, 31)}


def test_a_long_stretch_of_bad_mails_holds_nobody(env):
    """坏的比五页还多：看过最后一页，后面的取得出来，照样一封一封记下来，接着往后收。"""
    imap = FakeImap({u: make_eml(f"第 {u} 封", "x", message_id=f"<{u}@example.com>") for u in range(1, 151)})
    imap.unreadable = set(range(1, 131))
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {}) == 20
    assert boxes == saved(env) and (boxes["INBOX"]["last_uid"], boxes["INBOX"]["ahead"]) == (0, 150)
    assert set(boxes["INBOX"]["stuck"]) == {str(u) for u in range(1, 131)} and "down" not in boxes["INBOX"]


def test_mail_that_makes_the_server_hang_up(env):
    """服务器一读到坏了的那封就断开：再连一条，跳过它取别的。"""
    imap = FakeImap({1: A, 2: B, 3: C})
    imap.kills = {2}
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {}) == 2
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 1 and "abort（test_mail_collector.py" in stuck(env)


def test_search_refused_is_not_an_empty_mailbox(env):
    imap = FakeImap({1: A})
    imap.search_no = True
    with pytest.raises(Exception, match="SERVERBUG"):
        sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {})
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 0
    assert "INBOX 从第 1 个起停住了" in stuck(env) and "SERVERBUG" in stuck(env)
    imap.search_no = False
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 1
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 1}} and stuck(env) == "[]"


def test_search_answer_in_several_lines(env):
    imap = FakeImap({1: A, 2: B, 3: C})
    imap.search_lines = True
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {}) == 3
    assert boxes["INBOX"]["last_uid"] == 3


class Refusing:
    """总账不收带这个 Message-ID 的邮件：带着它的那一批整批被拒。"""

    def __init__(self, inner, bad: str, status: int = 422):
        self.inner, self.bad, self.status, self.exchange = inner, bad, status, inner.exchange

    def upload(self, records, blobs=None, cursors=None, **kw):
        if any(r["payload"]["message_id"] == self.bad for r in records):
            raise UploadError(self.status, {"error": "bad_batch", "detail": "编的：不收"})
        return self.inner.upload(records, blobs, cursors=cursors, **kw)


@pytest.mark.parametrize("status", [422, 500])
def test_mail_the_ledger_refuses_blocks_nobody(env, status):
    imap = FakeImap({1: A, 2: B, 3: C})
    client = Refusing(env.w, "<b@example.com>", status)
    assert sync_mailbox(imap, client, SOURCE, "INBOX", boxes := {}) == 2
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 1
    assert "2" in stuck(env) and str(status) in stuck(env)
    client.bad = ""                                       # 修好了：补上
    assert sync_mailbox(imap, client, SOURCE, "INBOX", boxes) == 1
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 3}}


def test_mail_with_headers_the_ledger_cannot_hold(env):
    """主题里有 NUL、收件人长到超过一条的上限、头写坏了解析器都读不了：都照收，原信一个字节不改。"""
    nul = b"Message-ID: <n@example.com>\r\nDate: Thu, 03 Dec 2026 21:30:00 +0000\r\nSubject: a\x00b\r\n\r\nx"
    to = ", ".join(f"p{i}@example.com" for i in range(40_000)).encode()
    long = b"Message-ID: <l@example.com>\r\nDate: Thu, 03 Dec 2026 21:30:00 +0000\r\nSubject: all\r\nTo: " + to + b"\r\n\r\nx"
    # utf-7 能写出落单的代理项，email 库读这个头会抛异常
    odd = b"Message-ID: <o@example.com>\r\nDate: 1 Jan 2026 00:00:00 +99999999999999\r\nSubject: =?utf-7?q?+2AA-?=\r\n\r\nx"
    imap = FakeImap({1: nul, 2: long, 3: odd, 4: b"", 5: A})
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {}) == 5
    assert boxes == {"INBOX": {"uidvalidity": 7, "last_uid": 5}} and stuck(env) == "[]"
    assert "ab" in subjects(env) or "a b" in subjects(env)
    for raw in (nul, long, odd, b"", A):
        got = env.http.get(f"/v1/blobs/sha256:{hashlib.sha256(raw).hexdigest()}", headers=env.r.headers)
        assert got.status_code == 200 and got.content == raw


# ───────────── 时间不知道的邮件 ─────────────

NO_DATE = b"Message-ID: <nodate@example.com>\r\nSubject: no date\r\n\r\nx"
BAD_DATE = b"Message-ID: <baddate@example.com>\r\nSubject: bad date\r\nDate: yesterday-ish\r\n\r\nx"
RELAYED = (b"Received: from mx (mx [192.0.2.1]) by in; Fri, 04 Dec 2026 08:00:05 +0800\r\n"
           b"Received: from a by mx; Fri, 04 Dec 2026 07:59:00 +0800\r\n" + NO_DATE.replace(b"nodate", b"relayed"))


def when(env, message_id: str) -> tuple[int, str | None]:
    with env.pool.connection() as conn:
        r = conn.execute("SELECT extract(epoch FROM t_event)::bigint AS s, payload->>'time_from' AS f FROM records"
                         " WHERE payload->>'message_id' = %s", (message_id,)).fetchall()
    assert len(r) == 1
    return r[0]["s"], r[0]["f"]


def test_mail_without_a_date_is_the_same_mail_next_time(env, tmp_path, monkeypatch):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(imap_mail.time, "time", lambda: clock[0])
    imap = FakeImap({1: NO_DATE, 2: BAD_DATE, 3: RELAYED, 4: NO_DATE.replace(b"nodate", b"unknown")})
    imap.dates[2] = "01-Jan-1970 00:00:00 +0000"          # 0 毫秒也是一个时间，不是没有
    imap.dates[4] = None
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", {}) == 4
    clock[0] += 10
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", {}) == 0
    assert when(env, "<nodate@example.com>") == (ms("2026-12-03T21:30:00") // 1000, "server")
    assert when(env, "<baddate@example.com>") == (0, "server")
    assert when(env, "<relayed@example.com>") == (ms("2026-12-04T00:00:05") // 1000, "received")
    assert when(env, "<unknown@example.com>") == (0, "unknown")      # 明说不知道，不拿“现在”顶

    # 从文件夹导入：没有 Received 的用文件时间；同一封信从哪儿来都一样
    for name, raw in (("x.eml", NO_DATE.replace(b"nodate", b"file")), ("y.eml", RELAYED)):
        (tmp_path / name).write_bytes(raw)
        os.utime(tmp_path / name, (1_790_000_000, 1_790_000_000))
    assert import_dir(env.w, str(tmp_path), SOURCE) == 1
    clock[0] += 10
    assert import_dir(env.w, str(tmp_path), SOURCE) == 0
    assert when(env, "<file@example.com>") == (1_790_000_000, "file")


def test_mail_with_a_date_says_nothing_about_where_the_time_is_from():
    rec, _ = email_to_record(A, SOURCE)
    assert "time_from" not in rec["payload"]


def huge(i: str) -> bytes:
    return f"Message-ID: <{i}@example.com>\r\nDate: Thu, 03 Dec 2026 21:30:00 +0000\r\nSubject: 群发\r\nTo: ".encode() + b"someone@example.com, " * 40_000 + b"x@example.com\r\n\r\nx"


def test_mail_the_real_ledger_refuses(env, monkeypatch):
    """真的收件接口不收这一封：别的都进去，书签停在它前面，status 里看得见；新增几封数得对。"""
    monkeypatch.setattr(imap_mail, "MAX_PAYLOAD_BYTES", 10**9)       # 采集器以为放得下
    imap = FakeImap({1: A, 2: huge("big"), 3: C})
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes := {}) == 2
    assert boxes == saved(env) and boxes["INBOX"]["last_uid"] == 1 and "payload 太大" in stuck(env)
    monkeypatch.undo()
    assert sync_mailbox(imap, env.w, SOURCE, "INBOX", boxes) == 1
    assert boxes == saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 3}} and len(subjects(env)) == 3


def test_mail_with_a_date_the_ledger_cannot_hold(env):
    """Date 写的是总账放不下的年份：当成读不懂，用收到的时间，信照收。"""
    raw = b"Message-ID: <far@example.com>\r\nDate: Fri, 31 Dec 9999 23:59:59 +0000\r\nSubject: x\r\n\r\nx"
    assert sync_mailbox(FakeImap({1: raw}), env.w, SOURCE, "INBOX", boxes := {}) == 1
    assert boxes["INBOX"]["last_uid"] == 1 and when(env, "<far@example.com>")[1] == "server"


# ───────────── 导入文件夹 ─────────────

def test_import_dir_goes_past_a_bad_file(env, tmp_path):
    for i, raw in enumerate((A, B, C)):
        (tmp_path / f"{i}.eml").write_bytes(raw)
    (tmp_path / "UPPER.EML").write_bytes(D)               # 扩展名大写的也是邮件
    with pytest.raises(SystemExit, match="1.eml"):        # 没进去的说出来，不当成成功
        import_dir(Refusing(env.w, "<b@example.com>"), str(tmp_path), SOURCE)
    assert len(subjects(env)) == 3
    with pytest.raises(SystemExit):
        import_dir(env.w, str(tmp_path / "没有这个文件夹"), SOURCE)


def test_import_dir_counts_what_the_ledger_kept(env, tmp_path, monkeypatch):
    monkeypatch.setattr(imap_mail, "MAX_PAYLOAD_BYTES", 10**9)
    for i, raw in enumerate((A, huge("big"), C)):
        (tmp_path / f"{i}.eml").write_bytes(raw)
    with pytest.raises(SystemExit, match="新增 2 封，1 封没进去：\n.*1.eml.*payload 太大"):
        import_dir(env.w, str(tmp_path), SOURCE)
    assert len(subjects(env)) == 2


# ───────────── 常驻的循环 ─────────────

class Stop(Exception):
    pass


class Mailbox:
    """imaplib.IMAP4_SSL 的替身：每次连接都是同一个假邮箱，可以让某一次连接、登录、取信出错。"""

    def __init__(self, box: FakeImap):
        self.box, self.fail, self.logins, self.closed = box, {}, 0, 0

    def __call__(self, host, port, **kw):
        assert kw["timeout"]                              # 没有时限的话，网络半断时会一直等下去
        assert kw["ssl_context"].verify_mode == ssl.CERT_REQUIRED      # 密码只给证书对的那台
        self.trip("connect")
        self.box.dead = False
        return self

    def noop(self):
        self.box.noop()

    def trip(self, what: str):
        if (e := self.fail.pop(what, None)) is not None:
            raise e

    def login(self, user, password):
        self.logins += 1
        self.trip("login")

    def select(self, mailbox, readonly=False):
        self.trip(f"select {mailbox}")
        if mailbox == '"&bKFnCXaE-"':                       # 「没有的」
            return "NO", [b"[NONEXISTENT] Unknown Mailbox"]
        return self.box.select(mailbox, readonly)

    def response(self, code):
        return self.box.response(code)

    def uid(self, command, *args):
        if command in self.fail:
            self.box.dead = True
        self.trip(command)
        return self.box.uid(command, *args)

    def logout(self):
        self.closed += 1

    def shutdown(self):
        self.closed += 1


@pytest.fixture()
def mail_env(env, monkeypatch):
    """跑几轮常驻的循环：每一轮睡之前调 between[第几轮]，调完最后一个就停。"""
    monkeypatch.setenv("IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("IMAP_USER", "me@example.com")
    monkeypatch.setenv("IMAP_PASSWORD", "test-password")
    server = Mailbox(FakeImap({1: A, 2: B}))
    monkeypatch.setattr(imaplib, "IMAP4_SSL", server)

    def rounds(client, *between):
        left = list(between)

        def sleep(_s):
            if not left:
                raise Stop
            left.pop(0)()

        monkeypatch.setattr(imap_mail.time, "sleep", sleep)
        with pytest.raises(Stop):
            run_imap(client, SOURCE)
    return server, rounds


def flaky(env, *errors):
    """第一批上传时依次抛这些错，抛完就正常。"""
    client, left = Refusing(env.w, ""), list(errors)

    def upload(*a, **kw):
        if left:
            raise left.pop(0)
        return env.w.upload(*a, **kw)
    client.upload = upload
    return client


@pytest.mark.parametrize("error", [httpx.ConnectError("连不上"), httpx.ReadTimeout("超时"), httpx.RemoteProtocolError("断在半路")])
def test_loop_survives_a_broken_network(env, mail_env, error):
    server, rounds = mail_env
    rounds(flaky(env, error), lambda: None)
    assert saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 2}} and len(subjects(env)) == 2
    assert server.closed == server.logins == 2             # 每一轮的连接都关掉


@pytest.mark.parametrize("error", [TimeoutError("timed out"), imaplib.IMAP4.abort("socket error: EOF"), ConnectionResetError("reset")])
@pytest.mark.parametrize("what", ["select", "search", "select again"])
def test_a_folder_that_hangs_does_not_stop_the_others(env, mail_env, monkeypatch, what, error):
    """头一个文件夹一打开、一问就超时、断线（最大的那个常这样），或者取信断了、重连以后打不开它：记进它的书签，重连，别的文件夹照收。好了从原来的地方接着来。"""
    server, rounds = mail_env
    monkeypatch.setenv("IMAP_MAILBOXES", "大的,INBOX")
    big, at, seen = imap_mail.mailbox_name("大的"), [""], [0]
    select, uid = server.select, server.uid

    def die():
        server.box.dead = True
        raise error

    def opened(box, readonly=False):
        assert not server.box.dead
        at[0] = box
        seen[0] += box == big
        return die() if what == "select" and box == big or what == "select again" and box == big and seen[0] % 2 == 0 else select(box, readonly)

    def asked(command, *args):
        if at[0] == big and (what == "search" and command == "search" or what == "select again" and command == "fetch"):
            die()
        return uid(command, *args)
    monkeypatch.setattr(server, "select", opened)
    monkeypatch.setattr(server, "uid", asked)
    rounds(env.w, lambda: None)
    assert saved(env)["INBOX"] == {"uidvalidity": 7, "last_uid": 2} and len(subjects(env)) == 2
    assert "大的 从第 1 个起停住了" in stuck(env) and saved(env)["大的"]["last_uid"] == 0
    monkeypatch.setattr(server, "select", select)
    monkeypatch.setattr(server, "uid", uid)
    server.box.messages[3] = C
    rounds(env.w)
    assert saved(env) == {b: {"uidvalidity": 7, "last_uid": 3} for b in ("大的", "INBOX")} and stuck(env) == "[]"


def test_a_folder_is_not_blamed_when_the_server_is_gone(env, mail_env):
    """打开文件夹时断了，又连不上：是邮箱断了，不记在这个文件夹上，下一轮再来。"""
    server, rounds = mail_env
    server.fail = {"select \"INBOX\"": TimeoutError("timed out")}
    connects = iter([None, ConnectionRefusedError("refused")])
    real = server.trip
    server.trip = lambda what: (_ for _ in ()).throw(e) if what == "connect" and (e := next(connects, None)) else real(what)
    rounds(env.w)
    assert env.scalar("SELECT count(*) FROM sources WHERE cursor IS NOT NULL") == 0 and subjects(env) == []
    rounds(env.w)
    assert saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 2}}


def test_loop_survives_the_mail_server_going_away(env, mail_env):
    server, rounds = mail_env
    server.fail = {"connect": TimeoutError("timed out")}
    rounds(env.w, lambda: server.fail.update(login=imaplib.IMAP4.abort("socket error: EOF")),
           lambda: server.fail.update(fetch=imaplib.IMAP4.abort("command: UID => socket error: EOF")),
           lambda: server.fail.update(login=imaplib.IMAP4.error("[UNAVAILABLE] Temporary authentication failure")),
           lambda: None)
    assert saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 2}} and len(subjects(env)) == 2


@pytest.mark.parametrize("activity,effect", [("retain", "deny"), ("access", "revoke")])
def test_loop_stops_at_a_withheld_bookmark_and_continues_there(env, mail_env, monkeypatch, activity, effect):
    """书签不给看不是从没收到过：不登录邮箱、不从头取、不送，说出来、退出。准了以后从存着的 UID 接着取。"""
    server, rounds = mail_env
    rounds(env.w)
    server.box.messages[3] = C
    kept = lambda: env.scalar("SELECT to_jsonb(s) FROM sources s WHERE source_id = %s", SOURCE)
    before, logins, party = kept(), server.logins, "this-machine" if activity == "retain" else env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")

    def decide(what: str) -> None:
        with env.pool.connection() as conn:
            authorization.decide(conn, SOURCE, activity, party, what)
    decide(effect)
    with monkeypatch.context() as m:
        m.setattr(imap_mail.time, "sleep", lambda s: pytest.fail("还在等"))
        m.setattr(env.w, "upload", lambda *a, **kw: pytest.fail("还在送"))
        with pytest.raises(UploadError, match="not_authorized"):
            run_imap(env.w, SOURCE)
    assert kept() == before and server.logins == logins
    decide("allow")
    assert saved(env) == before["cursor"]["mailboxes"] == {"INBOX": {"uidvalidity": 7, "last_uid": 2}}
    server.box.asked.clear()
    rounds(env.w)
    assert server.box.asked[0] == ("search", "3:*") and saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 3}} and len(subjects(env)) == 3


def test_a_renamed_account_keeps_its_source(env, mail_env, monkeypatch):
    """没写 MAIL_SOURCE 就停，不照登录名拼一个来源从头收，删掉的那封就回不来：新登录名的来源有空书签、收过，都不算数。来源编号写原来的：接着收，删过的还管得到。"""
    server, _ = mail_env
    secret = server.box.messages[1] = make_eml("secret", "to be erased", date="Thu, 03 Dec 2026 20:00:00 +0000", message_id="<s@example.com>")
    monkeypatch.setattr(imap_mail, "Client", lambda _url, _token: env.w)
    for k in ("LOCAL_HELPER_URL", "LOCAL_HELPER_TOKEN"):
        monkeypatch.setenv(k, "test")

    def asleep(_s):
        raise Stop
    monkeypatch.setattr(imap_mail.time, "sleep", asleep)

    def once(user: str, source: str) -> None:
        monkeypatch.setenv("IMAP_USER", user)
        monkeypatch.setenv("MAIL_SOURCE", source)
        with pytest.raises(Stop):
            imap_mail.main(["imap"])
    ledger = lambda: env.scalar("SELECT jsonb_agg(jsonb_build_array(source_id, ext_id, erased_by IS NULL) ORDER BY seq) FROM records WHERE kind = 'email'")
    once("me@example.com", SOURCE)
    assert ledger() == [[SOURCE, hashlib.sha256(x).hexdigest(), True] for x in (secret, B)]
    t = env.scalar("SELECT t_event FROM records WHERE ext_id = %s", hashlib.sha256(secret).hexdigest())
    erase.execute(env.pool, env.ctx.blobs, Scope(t, t + timedelta(seconds=1), source=SOURCE), by="test", screenpipe=None)
    before, logins = ledger(), server.logins
    assert [x[2] for x in before] == [False, True]
    new = "mail:me.new@example.com"
    kept = lambda: env.scalar("SELECT to_jsonb(s) FROM sources s WHERE source_id = %s", new)
    for known in (False, True):
        if known:
            env.w.upload([], cursors={new: {"mailboxes": {}}})
        row = kept()
        for user in ("me.new@example.com", "me@example.com"):      # 换没换过，从这里看是一样的
            for how in (["imap"], ["dir", os.path.dirname(__file__)]):
                monkeypatch.setenv("IMAP_USER", user)
                monkeypatch.delenv("MAIL_SOURCE", raising=False)
                with pytest.raises(SystemExit, match="没有写 MAIL_SOURCE"):
                    imap_mail.main(how)
        assert ledger() == before and server.logins == logins and kept() == row and (row is not None) == known
    server.box.validity += 1                               # 编号重排过，每一封都再取一遍
    once("me.new@example.com", SOURCE)
    assert {tuple(x[:2]) for x in ledger() if x[2]} == {(SOURCE, hashlib.sha256(B).hexdigest())}


def test_wrong_password_says_so_and_stops(env, mail_env):
    server, _ = mail_env
    server.fail = {"login": imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials (Failure)")}
    with pytest.raises(SystemExit, match="IMAP_PASSWORD"):
        run_imap(env.w, SOURCE)
    with pytest.raises(UploadError, match="401"):          # local-helper 的令牌不对：也不是等得好的
        run_imap(Client(token="lh_wrong", http=env.http), SOURCE)


@pytest.mark.parametrize("name, sent", [
    ("INBOX", "INBOX"), ("[Gmail]/All Mail", "[Gmail]/All Mail"), ("已发送", "&XfJT0ZAB-"), ("R&D", "R&-D"),
    ("~peter/mail/台北/日本語", "~peter/mail/&U,BTFw-/&ZeVnLIqe-"),        # RFC 3501 5.1.3 里的例子
    ("工作 & 2026 📎", "&XeVPXA- &- 2026 &2D3czg-"), ('a "b" \\c', 'a \\"b\\" \\\\c')])
def test_mailbox_names_are_sent_the_way_imap_writes_them(name, sent):
    assert imap_mail.mailbox_name(name) == f'"{sent}"'


def test_mailbox_with_a_chinese_name(env, mail_env, monkeypatch):
    """文件夹名是中文的照收，书签里还用原来的名字，别的文件夹不受影响。"""
    server, rounds = mail_env
    server.fail = {}
    asked, select = [], server.select
    monkeypatch.setattr(server, "select", lambda box, readonly=False: (asked.append(box), select(box, readonly))[1])
    monkeypatch.setenv("IMAP_MAILBOXES", "已发送,INBOX")
    rounds(env.w)
    assert asked == ['"&XfJT0ZAB-"', '"INBOX"'] and set(saved(env)) == {"已发送", "INBOX"}
    assert len(subjects(env)) == 2


def test_one_missing_mailbox_does_not_stop_the_others(env, mail_env, monkeypatch, caplog):
    server, rounds = mail_env
    monkeypatch.setenv("IMAP_MAILBOXES", "没有的,INBOX")
    rounds(env.w)
    assert saved(env)["INBOX"]["last_uid"] == 2
    assert "没有的" in caplog.text and "NONEXISTENT" in caplog.text
    assert "没有的 从第 1 个起停住了" in stuck(env) and "NONEXISTENT" in stuck(env)
    monkeypatch.setenv("IMAP_MAILBOXES", "INBOX")           # 名字改对了：没有新邮件，写错的那个也不再报
    rounds(env.w)
    assert saved(env) == {"INBOX": {"uidvalidity": 7, "last_uid": 2}} and stuck(env) == "[]"
