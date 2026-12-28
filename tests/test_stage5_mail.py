"""In-process kernel, throwaway ledger, IMAP collector parser and synthetic RFC822 originals."""
import base64
from dataclasses import replace
from email.message import EmailMessage

import jsonschema
import pytest

from collectors.imap_mail import email_to_record
from local_helper import auth, local_tools, operations
from local_helper.mail_tools import Account
from test_secretary import lh
from test_stage4_mail import setup

SOURCE = "mail:synthetic@example.org"
NAMES = frozenset("mail." + s for s in ("accounts", "search", "read", "thread", "attachments", "attachment"))
RAW = b"\xff\xfe\x00\x01SYNTHETIC-VALUE"


def put(env, mid, body="正文：合成签收单", *, source=SOURCE, parent=None, refs=None, files=False):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = "同一个标题", "sender@example.org", "me@example.org"
    msg["Message-ID"], msg["Date"] = f"<{mid}@example.org>", "Thu, 03 Dec 2026 21:30:00 +0000"
    if parent:
        msg["In-Reply-To"] = f"<{parent}@example.org>"
    if refs:
        msg["References"] = refs
    msg.set_content(body)
    if files:
        msg.add_alternative(f"<p>{body}</p><script>blocked()</script>", subtype="html")
        msg.add_attachment(RAW, maintype="application", subtype="octet-stream", filename="../合成.bin")
        msg.add_attachment("单独的附件机密", subtype="plain")  # Explicit attachment, no filename.
    record, originals = email_to_record(msg.as_bytes(), source)
    env.w.upload([record], originals)
    return record["ext_id"]


class Host:
    """Build the real tool kernel and a read-only test token. No host settings are loaded."""
    def __init__(self, env, *, owner=None, settings=None):
        self.env = env
        self.current = []
        with env.pool.connection() as conn:
            self.owner = owner or auth.create_device(conn, "synthetic", "server")
            self.token = auth.create_token(conn, self.owner, ["read"])
        self.kernel = local_tools.LocalData(env.pool, settings, env.ctx.blobs, accounts=lambda: tuple(self.current))
        self.client = self.kernel.client(self.token)
        self.grant()

    def grant(self, **options):
        with self.env.pool.connection() as conn:
            operations.grant(conn, self.token, tools=NAMES, **options)

    def local(self, name="box", source=SOURCE):
        device = self.env.scalar("SELECT device_id FROM sources WHERE source_id=%s", source)
        account = Account(name, self.owner, NAMES, source, device)
        self.current.append(account)
        return account

    def call(self, op, **args):
        return self.client.call("mail." + op, {"account": "box", **args} if op != "accounts" else args)

    def ok(self, op, **args):
        receipt = self.call(op, **args)
        assert receipt.state == "confirmed" and receipt.code == "ok", receipt
        return receipt.data


def test_only_explicit_read_tools_and_schema(env):
    host = Host(env)
    assert {t["name"] for t in host.client.list_tools()} == NAMES
    for name in NAMES:
        spec = host.client.describe_tool(name)
        assert spec["resource"] == "mail" and spec["scope"] == spec["effect"] == "read"
        assert spec["input"]["additionalProperties"] is False
        assert set(spec["evidence"]) <= set(spec["output"]["properties"])
        assert "mail_unauthorized" in spec["errors"]
    for op, args in [
        ("search", dict(limit=True)), ("search", dict(source=SOURCE)), ("search", dict(limit=0)),
        ("accounts", dict(account="box")), ("read", dict(id="x", offset=-1)),
        ("read", dict(id="x", size=65537)), ("attachment", dict(id="x")),
        ("attachments", dict(id="x", attachment="key")), ("thread", dict(id="x")),
        ("search", dict(scope="read")), ("search", dict(owner=host.owner)),
    ]:
        assert host.call(op, **args).code == "invalid_schema"
    assert host.call("send").code == "tool_unavailable"
    assert host.ok("accounts") == dict(accounts=[], next_cursor=None)


def test_signed_header_watch_is_never_a_tool_body_or_file_grant(lh, monkeypatch):
    user, spec = setup(lh, monkeypatch)
    host = Host(lh.env, owner=user.device_id, settings=lh.app.s)
    assert lh.app.s.mail_watch_grants == ((spec["source"], spec["device"], user.device_id),)
    key = lh.scalar("SELECT ext_id FROM records WHERE source_id=%s", spec["source"])
    assert host.ok("accounts")["accounts"] == []
    for op in ("search", "read", "attachments", "attachment"):
        args = {} if op == "search" else {"id": key}
        if op == "attachment":
            args["attachment"] = "file"
        assert host.call(op, **args).code == "mail_unauthorized"
    a = host.local(source=spec["source"])
    host.current[:] = [replace(a, scopes=frozenset({"mail.search"}))]
    assert [row["id"] for row in host.ok("search")["messages"]] == [key]
    assert host.call("read", id=key).code == "mail_unauthorized"
    assert "支付" not in str(host.ok("search"))
    assert not lh.cloud.bodies


def test_local_query_pages_data_freshness_and_tombstone(env):
    a = put(env, "a", "签收字样合成")
    b = put(env, "b", "字样二")
    hidden = put(env, "c", "签收字样合成", source="mail:other")
    host = Host(env)
    host.local()
    assert host.call("search", q="签收").code == "mail_index_pending"
    env.project()
    assert host.call("search", q="    ").code == "mail_invalid_query"
    found = host.ok("search", q="签收")
    assert [row["id"] for row in found["messages"]] == [a]
    assert found["messages"][0]["time_source"] == "date" and not found["messages"][0]["headers_partial"]
    assert found["provider"] == "local" and found["last_received_ms"] and found["checked_ms"]
    assert found["revision"] and not found["next_cursor"]
    assert "字样合成" not in str(found)
    assert host.call("read", id=hidden).code == "mail_not_found"
    assert host.call("read", id="../dummy").code == "mail_invalid_id"
    one = host.ok("search", limit=1)
    cursor = one["next_cursor"]
    assert [row["id"] for row in one["messages"]] == [b] and cursor
    two = host.ok("search", cursor=cursor)
    assert [row["id"] for row in two["messages"]] == [a] and two["next_cursor"] is None
    assert host.call("search", q="签收", cursor=cursor).code == "invalid_cursor"
    assert host.call("search", cursor="x" + cursor).code == "invalid_cursor"
    assert host.call("thread", thread_id=a, cursor=cursor).code == "invalid_cursor"
    env.w.upload([dict(source=SOURCE, kind="email", ext_id=b, gone=True, t_event_ms=1_900_000_000_000,
                       t_captured_ms=1_900_000_000_000, payload={})], {})
    assert host.call("search", cursor=cursor).code == "stale_cursor"
    assert host.call("read", id=b).code == "mail_not_found"
    assert [row["id"] for row in host.ok("search")["messages"]] == [a]


def test_local_threads_explicit_links_not_subject_or_cross_source(env):
    a, b = put(env, "a"), put(env, "b", parent="a")
    c = put(env, "c", refs="<a@example.org> <b@example.org>")
    put(env, "d")
    put(env, "e", parent="a", source="mail:elsewhere")
    host = Host(env)
    host.local()
    first = host.ok("thread", thread_id=b, limit=2)
    assert [m["id"] for m in first["messages"]] == [a, b]
    assert {m["thread_id"] for m in first["messages"]} == {b}
    last = host.ok("thread", thread_id=b, cursor=first["next_cursor"])
    assert [m["id"] for m in last["messages"]] == [c] and not last["next_cursor"]
    put(env, "a", "不同原文同编号")
    assert host.call("thread", thread_id=b).code == "mail_ambiguous"


def test_body_and_attached_parts_have_separate_ids_offsets_and_permissions(env):
    a, b = put(env, "a", files=True), put(env, "b", files=True)
    host = Host(env)
    account = host.local()
    result = host.call("read", id=a, size=3)
    assert result.state == "confirmed", result
    doc = result.data
    jsonschema.validate(doc, host.client.describe_tool("mail.read")["output"])
    assert doc["header"]["id"] == a and doc["next_offset"] == 3
    tail = host.ok("read", id=a, offset=3)
    assert doc["body"] + tail["body"] == "正文：合成签收单"
    assert tail["next_offset"] is None and tail["total"] == len("正文：合成签收单")
    assert host.call("read", id=a, offset=1000).code == "mail_invalid_offset"
    first = host.ok("attachments", id=a, limit=1)
    item, = first["attachments"]
    assert item["filename"] == "../合成.bin" and first["next_cursor"]
    second = host.ok("attachments", id=a, cursor=first["next_cursor"])
    assert second["attachments"][0]["filename"] is None and second["next_cursor"] is None
    assert "附件机密" not in str([doc, tail, second])
    assert host.call("attachment", id=b, attachment=item["id"]).code == "mail_not_found"
    one = host.ok("attachment", id=a, attachment=item["id"], size=2)
    two = host.ok("attachment", id=a, attachment=item["id"], offset=one["next_offset"])
    assert base64.b64decode(one["data_base64"]) + base64.b64decode(two["data_base64"]) == RAW
    assert one["total"] == len(RAW) and two["next_offset"] is None
    host.current[:] = [replace(account, scopes=NAMES - {"mail.attachment"})]
    assert host.call("attachment", id=a, attachment=item["id"]).code == "mail_unauthorized"
    assert host.client.result(result.operation_id).data is None
    assert env.scalar("SELECT bool_and(restricted) FROM tool_access")
    saved = env.scalar("SELECT json_agg(t)::text FROM tool_operations t")
    assert not any(text in saved for text in [a, "合成", "机密", "SYNTHETIC", one["data_base64"]])


def test_live_binding_collector_and_account_limits(env):
    a = put(env, "a")
    host = Host(env)
    account = host.local()
    host.local("second")
    host.grant(targets=["mail:second"])
    assert [x["id"] for x in host.ok("accounts")["accounts"]] == ["second"]
    assert host.call("read", id=a).code == "scope_denied"
    host.grant()
    first = host.ok("accounts", limit=1)
    assert first["next_cursor"] and SOURCE not in str(first) and account.collector not in str(first)
    host.current[0] = replace(account, version="2")
    assert host.call("accounts", cursor=first["next_cursor"]).code == "stale_cursor"
    host.current[0] = account
    host.current.pop()
    assert host.call("accounts", cursor=first["next_cursor"]).code == "stale_cursor"
    host.current[:] = [replace(account, owner="not_this_device")]
    assert host.call("read", id=a).code == "mail_unauthorized"
    host.current[:] = [account, account]
    assert host.call("read", id=a).code == "mail_unauthorized"
    host.current[:] = [account]
    with env.pool.connection() as conn:
        conn.execute("UPDATE devices SET revoked_at=now() WHERE device_id=%s", (account.collector,))
    assert host.ok("accounts")["accounts"] == []
    assert host.call("read", id=a).code == "revoked"


@pytest.mark.parametrize("failure,expected", [("corrupt", "mail_integrity"), ("lost", "mail_unavailable"),
                                                ("revoked", "mail_unauthorized")])
def test_local_original_and_last_delivery_recheck(env, monkeypatch, failure, expected):
    a = put(env, "a")
    host = Host(env)
    host.local()
    original = env.ctx.blobs.get_bytes

    def changed(key):
        if failure == "corrupt":
            return b"wrong original"
        if failure == "lost":
            raise FileNotFoundError("do not reveal this path")
        host.current.clear()
        return original(key)

    monkeypatch.setattr(env.ctx.blobs, "get_bytes", changed)
    result = host.call("read", id=a)
    assert (result.code, result.data) == (expected, None)
    assert "path" not in str(result)


def test_standalone_local_reads_leave_no_signed_turn_evidence(env):
    key = put(env, "independent")
    host = Host(env)
    host.local()
    assert host.ok("read", id=key)["body"]
    assert env.scalar("SELECT count(*) FROM tool_mail_evidence") == 0
    assert env.scalar("SELECT count(*) FROM tool_deliveries") == 0
