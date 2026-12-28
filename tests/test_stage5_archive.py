"""Read actual local projections using tool credentials. The only vector here is synthetic."""
from base64 import b64decode
from hashlib import sha256

import jsonschema
import pytest

from conftest import email_record, make_eml, ms, note
from test_end_to_end import CALENDAR
from test_stage5_local import checked, scoped
from local_helper import archive_tools
from local_helper.secretary import steps

NOTES = dict(source="iphone:notes", kind="note")
AGENDA = dict(source=CALENDAR["source"], kind=CALENDAR["kind"])


def reader(env, targets=None):
    return scoped(env, [t.name for t in archive_tools.tools(env.ctx.blobs)], targets=targets)[0]


def test_no_implicit_embedding_and_exact_window(env, monkeypatch):
    env.w.upload([note(f"folder-{i}", f"样本{i} 图册交付", t=f"2026-12-0{i}T12:00:00") for i in range(1, 5)])
    env.project()
    q = env.embedder.embed_query("样本3 图册交付")
    calls = env.embedder.texts_embedded
    monkeypatch.setattr(env.embedder, "embed_query", lambda *args: pytest.fail("unexpected inference"))
    c = reader(env)
    for item in c.list_tools():
        contract = c.describe_tool(item["name"])
        for form in ("input", "output"):
            jsonschema.Draft202012Validator.check_schema(contract[form])
        assert c.call(item["name"], {"allowed": True}).code == "invalid_schema"
    streams = checked(c, "records.sources", {})["items"]
    assert [(s["source"], s["kind"]) for s in streams] == [(NOTES["source"], NOTES["kind"])]
    sync = checked(c, "sync.status", NOTES)
    assert sync["space"] == env.embedder.space and sync["dimensions"] == len(q)
    assert sync["stream"]["received"] and sync["indexes"]
    window = dict(**NOTES, start="2026-12-02T12:00Z", end="2026-12-04T12:00Z")
    for stage, query in (("records.list", {}), ("records.search", {"query": {"text": "图册"}}),
                         ("records.search", {"query": {"space": sync["space"], "vector": q}})):
        spec = dict(**window, **query, limit=1)
        page = checked(c, stage, spec)
        assert page["next"] and len(page["items"]) == 1
        last = checked(c, stage, dict(spec, cursor=page["next"]))
        assert last["next"] is None and len(last["items"]) == 1
        assert {r["ext_id"] for r in page["items"] + last["items"]} == {"folder-2", "folder-3"}
        for hit in last["items"]:
            detail = checked(c, "records.read", dict(**NOTES, seq=hit["seq"]))
            assert detail["ext_id"] == hit["ext_id"] and "图册" in detail["payload"]["text"]
    assert c.call("records.search", dict(**NOTES, query=dict(vector=q, space="other"))).code == "vector_unavailable"
    assert c.call("records.search", dict(**NOTES, query=dict(text="甲", vector=q))).code == "invalid_schema"
    assert c.call("records.search", dict(**NOTES, query=dict(text=" "))).code == "empty_query"
    assert c.call("records.list", dict(**NOTES, start="bad")).code == "invalid_time"
    assert c.call("records.list", dict(**NOTES, start="2033-01-01", end="2032-02-01")).code == "invalid_interval"
    assert env.embedder.texts_embedded == calls


def test_stale_index_must_not_disclose_deleted_or_outdated_material(env):
    c = reader(env)
    rec = note("folio", "旧卷内容", t_captured_ms=ms("2025-01-02"))
    env.w.upload([rec, note("folio2", "第二卷")])
    env.project()
    req = dict(**NOTES, query={"text": "旧卷内容"})
    row, = checked(c, "records.search", req)["items"]
    first = checked(c, "records.list", dict(**NOTES, limit=1))
    env.w.upload([{**rec, "t_captured_ms": ms("2025-01-03"), "gone": True, "payload": {}}])
    stale = c.call("records.search", req)
    assert stale.code == "stale_index" and "旧卷内容" not in repr(stale)
    assert c.call("records.read", dict(**NOTES, seq=row["seq"])).code == "stale"
    assert c.call("records.list", dict(**NOTES, cursor=first["next"])).code == "stale_cursor"
    env.project()
    assert checked(c, "records.search", req)["items"] == []


def test_file_pages_are_bound_to_live_source_and_version_not_a_bare_digest(env):
    raw = b"synthetic-attachment"
    key = sha256(raw).hexdigest()
    mail, blobs = email_record(env.w, make_eml("private", "only the mail tool may read this"))
    env.w.upload([CALENDAR, mail, note("n", "初稿", blobs=[{"sha256": key, "role": "attachment"}])],
                 {**blobs, key: (raw, "text/plain")})
    env.project()
    c = reader(env, [archive_tools.target(**NOTES)])
    assert len(checked(c, "records.sources", {})["items"]) == 1
    assert c.call("calendar.events", AGENDA).code == "scope_denied"
    assert reader(env).call("records.list", dict(kind="email", source=mail["source"])).code == "scope_denied"
    assert reader(env).call("records.list", dict(kind="chat.fact", source="secretary")).code == "scope_denied"
    first, = checked(c, "records.list", NOTES)["items"]
    identity = dict(**NOTES, seq=first["seq"])
    b, = checked(c, "records.read", identity)["blobs"]
    assert b["sha256"] == key
    args = dict(**identity, sha256=key, size=8)
    gathered, offset = b"", 0
    while offset is not None:
        result = checked(c, "files.read", dict(args, offset=offset))
        gathered += b64decode(result["base64"])
        offset = result["next_offset"]
    assert gathered == raw
    assert c.call("files.read", dict(args, sha256=next(iter(blobs)))).code == "not_found"
    assert c.call("files.read", dict(args, offset=100)).code == "invalid_offset"
    with env.pool.connection() as conn:
        steps.did(conn, first["seq"], "archived", {"text": "do not disclose this body"})
    progress = checked(c, "jobs.status", identity)
    assert progress["steps"][0]["done"] and "do not disclose" not in repr(progress)


def test_calendar_overlap_and_local_time_only(env):
    env.w.upload([CALENDAR, dict(CALENDAR, source="iphone:other", ext_id="also")])
    env.project()
    c = reader(env)
    spec = dict(**AGENDA, start="2026-12-22T09:10Z", end="2026-12-22T09:15Z")
    event, = checked(c, "calendar.events", spec)["items"]
    assert event["title"] == CALENDAR["payload"]["title"] and event["source"] == AGENDA["source"]
    assert checked(c, "calendar.events", dict(spec, end="2026-12-22T09:00Z", start=None))["items"] == []
    assert checked(c, "calendar.events", dict(spec, identifier="missing"))["items"] == []
    args = dict(at="2026-11-01T01:30", zone="America/New_York", to="Asia/Shanghai")
    assert c.call("time.convert", args).code == "tool_unavailable"
    from local_helper.agent_tools import timezone
    from local_helper.agent_tools.host import Host
    from test_stage5_replay import issue
    _, token = issue(env, tools=["time.convert"], local_only=True)
    c = Host(env.pool, timezone.tools()).client(token)
    assert c.call("time.convert", args).code == "ambiguous_time"
    assert c.call("time.convert", dict(args, zone="No/SuchZone")).code == "invalid_zone"
    assert checked(c, "time.convert", dict(args, at="2026-11-01T01:30-04:00"))["local"] == "2026-11-01T13:30:00+08:00"
