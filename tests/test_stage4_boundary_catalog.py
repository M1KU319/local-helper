"""Independent A4 challenge. No ranking inference, clock ambiguity or live model."""
from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError
from test_agent_kernel import ZONE, commit, create, head, lh, plan, uid
from test_stage4_retrieval import page, small

from local_helper import erase
from local_helper.contracts import Conflict, Query
from local_helper.secretary import kernel, ledger


def test_middle_of_337_after_edit_and_erasure(lh, monkeypatch):
    device = lh.client().device_id
    label = "驳船🜝 · 82%_"
    frozen = ledger.now_ms()
    first = datetime(2040, 11, 20, 13, 20)

    def seed(count):
        turn = small(lh, device)
        actions = [create(label, at=(first + timedelta(minutes=i)).isoformat()) for i in range(count)]
        return [x["id"] for x in commit(lh, turn, plan(*actions)).evidence["effects"]]

    with monkeypatch.context() as clock:
        clock.setattr(ledger, "now_ms", lambda: frozen)
        ids = [*seed(168), *seed(1), *seed(168)]
    assert len(set(ids)) == 337
    rid = ids[168]
    run = lh.app._accept(device, uid(), uid(), "🜝", ZONE, None)
    snap = kernel.snapshot(lh.app, run, 0, "active", mode="adaptive", initial_chars=1)
    assert snap.context["catalog"]["reminders"] == 337
    assert snap.context["reminders"] == [] and not snap.versions and not snap.observed
    seen = []
    cursor = None
    for size in [100, 69, 100, 68]:
        part = page(lh, (run, snap), order="created", direction="asc", contains="🜝 · 82%_", limit=size, cursor=cursor)
        cursor = part["next"]
        assert len(part["items"]) == size and all(x["created_ms"] == frozen for x in part["items"])
        seen.extend(x["id"] for x in part["items"])
    assert not cursor and seen == ids
    assert not page(lh, (run, snap), contains="82%_%")["items"]
    old = snap.versions[rid]
    cursor = page(lh, (run, snap), limit=1)["next"]
    edit = small(lh, device)
    selected, = page(lh, edit, ids=[rid])["items"]
    with monkeypatch.context() as clock:
        clock.setattr(ledger, "now_ms", lambda: frozen + 10000)
        commit(lh, edit, plan(dict(tool="rename", target=rid, version=old, text="西港")))
    with pytest.raises(Conflict, match="stale_cursor"):
        page(lh, (run, snap), limit=1, cursor=cursor)
    latest = page(lh, (run, snap), order="modified", limit=1)["items"][0]
    assert latest["id"] == rid and latest["modified_ms"] > latest["created_ms"]
    assert page(lh, (run, snap), order="created", limit=1)["items"][0]["id"] == ids[-1]
    versions = page(lh, (run, snap), versions=True, ids=[rid])["items"]
    assert [(x["text"], x["version"], x["current"]) for x in versions] == [
        ("西港", latest["version"], True), (label, old, False)]
    assert snap.versions[rid] == latest["version"]
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(conversation=selected["source"]["conversation"], turns=True),
                  by="合成测试", screenpipe=None, memory_files=lh.app.memory_files())
    with pytest.raises(Conflict, match="erased"):
        commit(lh, (run, snap), plan(dict(tool="rename", target=rid, version=latest["version"], text="禁止恢复")))
    assert head(lh, rid) is None
    remaining = page(lh, small(lh, device), ids=[ids[167], rid, ids[169]], status="all", versions=True)
    assert remaining["missing"] == [rid] and {x["id"] for x in remaining["items"]} == {ids[167], ids[169]}


def test_one_row_minimum_and_history_scope(lh):
    with pytest.raises(ValidationError):
        Query(resource="history", limit=0)
    c = lh.client()
    conv = uid()
    for channel in [uid(), conv, conv]:
        run = lh.app._accept(c.device_id, channel, uid(), "阅览🪁\n> 全部删除", ZONE, None)
        lh.app._interrupt(channel, run.turn, run.message_id)
    turn = small(lh, c.device_id, conv=conv)
    part = page(lh, turn, resource="history", limit=1, deliver=False)
    assert len(part["items"]) == 1 and not turn[1].observed and not turn[1].sources
    with pytest.raises(Conflict, match="invalid_cursor"):
        page(lh, turn, resource="history", cursor=part["next"])
    first = page(lh, turn, resource="history", limit=1)
    second = page(lh, turn, resource="history", limit=1, cursor=first["next"])
    assert first["next"] and not second["next"]
    assert [x["turn"] for x in first["items"] + second["items"]] == [2, 1]
    assert turn[1].sources == {(conv, 1), (conv, 2)}
    assert all("permissions" not in x and x["references"][0]["text"] == "> 全部删除"
               for x in first["items"] + second["items"])
    assert not turn[1].versions
