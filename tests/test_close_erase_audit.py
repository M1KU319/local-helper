"""Signed read evidence and actual --turns deletion. No remote provider or model."""
from datetime import datetime, timezone
from hashlib import sha256

import pytest
from conftest import note
from decision_fixture import call, packet, terminal
from test_secretary import Lh, uid
from test_stage5_archive import AGENDA, CALENDAR, NOTES
from test_stage5_mail import NAMES, SOURCE, put
from test_stage5_replay import issue

from local_helper import archive_tools, erase, mail_tools
from local_helper.secretary import kernel, ledger
from local_helper.secretary.client import follow
from local_helper.agent_tools.signed import Services

MARK = "合成核验蓝图戊辛密小样"


@pytest.fixture
def desk(env, tmp_path):
    services = Services()
    app = Lh(env, tmp_path, services=services)
    try:
        device = app.client()
        accounts = []
        tools = [*NAMES, *(t.name for t in archive_tools.tools(env.ctx.blobs))]
        owner, token = issue(env, tools=tools, device=device.device_id)
        services.bind(owner, token, accounts=lambda: tuple(accounts))
        yield app, device, accounts
    finally:
        app.stop()


def mailbox(desk, env):
    _, device, accounts = desk
    collector = env.scalar("SELECT device_id FROM sources WHERE source_id=%s", SOURCE)
    accounts.append(mail_tools.Account("box", device.device_id, NAMES, SOURCE, collector, restricted=True))


def answer(desk, moves, *, conv=None, receipts=()):
    app, device, _ = desk
    conv = conv or uid()
    prompts = []

    def decide(prompt):
        data = packet(prompt)["input"]
        prompts.append(data)
        reply = moves[len(prompts) - 1]
        return reply(data) if callable(reply) else reply

    app.local.decision = decide
    scope = dict(tools=[], capabilities=["mail.read", "records.read"], receipts=list(receipts))
    result = follow(device.send(conv, uid(), "核对本地档案", scope=scope))
    assert result["end"]["type"] == "done" and not app.cloud.bodies, result["end"]
    with app.env.pool.connection() as conn:
        turn = ledger.turn_head(conn, conv, result["end"]["message"]["turn"])["payload"]
    return turn, prompts


def remove(env, source):
    scope = erase.Scope(datetime(2010, 1, 1, tzinfo=timezone.utc), source=source, turns=True)
    report = erase.execute(env.pool, env.ctx.blobs, scope, by="test", screenpipe=None)
    assert not env.scalar("SELECT count(*) FROM records WHERE source_id=%s AND erased_by IS NULL", source)
    assert report["turns"]["referencing"] == 1
    assert not env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE %s", f"%{MARK}%")


@pytest.mark.parametrize("source", ["mail", "records"])
def test_signed_material_and_its_answer_are_removed_together(desk, env, source):
    if source == "mail":
        key = put(env, "closure", MARK)
        mailbox(desk, env)
        request = call("mail.read", dict(account="box", id=key))
        origin = SOURCE
    else:
        env.w.upload([note("closure", MARK)])
        origin = NOTES["source"]
        request = call("records.read", dict(**NOTES, seq=env.scalar(
            "SELECT seq FROM records WHERE source_id=%s", origin)))

    def echo(view):
        item = view["steps"][0]["data"]
        material = item["body"] if source == "mail" else item["payload"]["text"]
        return terminal("answer", text="请核对：" + material.strip())

    record, _ = answer(desk, [request, echo])
    assert MARK in record["answer"] and not record["found"]
    version = env.scalar("SELECT seq FROM records WHERE source_id=%s", origin)
    assert {r["seq"] for r in record["read_refs"]} == {version}
    assert env.scalar("SELECT count(*) FROM tool_deliveries WHERE record_seq=%s", version) == 1
    remove(env, origin)


def test_replacing_a_search_does_not_discard_earlier_delivery(desk, env):
    env.w.upload([note("early", MARK)])
    env.project()
    request = lambda start: call("personal.search", {"from": start, "to": None, "keywords": [MARK]})
    first = request("2026-11-30T00:00:00")
    second = request("2030-01-01T00:00:00")
    record, prompts = answer(desk, [first, second, terminal("answer", text=MARK)])
    assert MARK in prompts[1]["materials"] and MARK not in prompts[2]["materials"]
    assert MARK in record["answer"] and not record["found"]
    remove(env, NOTES["source"])


def client(desk):
    app, device, _ = desk
    entrance = app.app
    run = entrance._accept(device.device_id, uid(), uid(), "核对", "UTC", None)
    with app.env.pool.connection() as conn:
        since = ledger.max_seq(conn)

    def gate(conn):
        kernel.authorize(entrance, conn, run, since)
    return entrance.services.client(entrance, run, gate=gate, outbound=lambda conn, to: gate(conn), since=since)


def delivered(env, api):
    with env.pool.connection() as conn:
        return api.observed(conn)


def delivered_for(env, api, name, args):
    result = api.call(name, args)
    assert result.state == "confirmed", result
    assert "records" not in result.evidence  # deletion references are internal
    with env.pool.connection() as conn:
        rows = conn.execute("SELECT record_seq FROM tool_deliveries WHERE operation_id=%s", (result.operation_id,))
        return result.data, {r["record_seq"] for r in rows}


def test_local_mail_pages_thread_and_attachments_only_claim_returned_records(desk, env):
    parent = put(env, "parent", files=True)
    child = put(env, "child", parent="parent")
    other = put(env, "elsewhere")
    mailbox(desk, env)
    versions = {key: env.scalar("SELECT seq FROM records WHERE ext_id=%s", key) for key in (parent, child, other)}
    api = client(desk)
    _, refs = delivered_for(env, api, "mail.accounts", {})
    assert not refs and delivered(env, api) == set()
    args = dict(account="box", thread_id=parent, limit=1)
    page, refs = delivered_for(env, api, "mail.thread", args)
    assert page["messages"][0]["id"] == parent and refs == delivered(env, api) == {versions[parent]}
    last, refs = delivered_for(env, api, "mail.thread", dict(args, cursor=page["next_cursor"]))
    assert last["messages"][0]["id"] == child and refs == {versions[child]}
    assert delivered(env, api) == {versions[parent], versions[child]}
    found, refs = delivered_for(env, api, "mail.search", dict(account="box", limit=2))
    assert len(refs) == 2 and refs == {versions[x["id"]] for x in found["messages"]}
    independent = client(desk)
    assert not delivered(env, independent)
    files, refs = delivered_for(env, independent, "mail.attachments", dict(account="box", id=parent, limit=1))
    assert refs == {versions[parent]}
    fetch = dict(account="box", id=parent, attachment=files["attachments"][0]["id"], size=1)
    chunk, refs = delivered_for(env, independent, "mail.attachment", fetch)
    assert chunk["next_offset"] == 1 and refs == {versions[parent]}
    assert independent.call("mail.attachment", dict(fetch, id=child)).state == "failed"
    assert delivered(env, independent) == {versions[parent]}


def test_ledger_pages_and_versioned_file_or_calendar_reads(desk, env):
    raw = b"simulated-file"
    key = sha256(raw).hexdigest()
    env.w.upload([CALENDAR, note("early", "第一份", t="2026-12-01T00:00:00"),
                  note("late", MARK, t="2026-12-02T00:00:00", blobs=[{"sha256": key, "role": "attachment"}])],
                 {key: (raw, "text/plain")})
    env.project()
    a, b = [env.scalar("SELECT seq FROM records WHERE ext_id=%s", k) for k in ("early", "late")]
    c = env.scalar("SELECT seq FROM records WHERE source_id=%s", AGENDA["source"])
    api = client(desk)
    for action, req in (("records.sources", {}), ("sync.status", NOTES)):
        assert not delivered_for(env, api, action, req)[1]
    page, refs = delivered_for(env, api, "records.list", dict(**NOTES, limit=1))
    assert page["items"][0]["seq"] == b and page["next"] and refs == delivered(env, api) == {b}
    _, refs = delivered_for(env, api, "records.list", dict(**NOTES, cursor=page["next"], limit=1))
    assert refs == {a}
    identity = dict(**NOTES, seq=b)
    for action, req in (
        ("records.search", dict(**NOTES, query=dict(text=MARK))),
        ("jobs.status", identity),
        ("files.read", dict(**identity, sha256=key, size=1)),
        ("records.read", identity),
    ):
        assert delivered_for(env, api, action, req)[1] == {b}
    assert delivered_for(env, api, "calendar.events", AGENDA)[1] == {c}
    assert delivered(env, api) == {a, b, c}
    assert not delivered(env, client(desk))


def test_linking_an_old_receipt_does_not_import_other_operations(desk, env):
    env.w.upload([note("left", MARK), note("right", "另一份")])
    left, right = [env.scalar("SELECT seq FROM records WHERE ext_id=%s", k) for k in ("left", "right")]
    conv = uid()
    first, _ = answer(desk, [call("records.read", dict(**NOTES, seq=n)) for n in (left, right)]
                      + [terminal("finish")], conv=conv)
    key = first["operations"][0]["operation_id"]
    second, prompts = answer(desk, [terminal("finish")], conv=conv, receipts=[key])
    assert prompts[0]["receipts"][0]["operation_id"] == key
    assert {ref["seq"] for ref in second["read_refs"]} == {left}
