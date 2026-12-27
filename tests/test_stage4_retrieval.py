"""Read-only catalog, signed scopes and conservative provenance. All data synthetic."""
from dataclasses import replace
import json

import pytest
from decision_fixture import apply, packet, terminal
from test_agent_kernel import ZONE, accepted, commit, create, head, lh, plan, uid
from test_authority import remember
from test_secretary_memory import ask, heads, picks_all_facts
from test_stage3_memory import candidate_ids, signed

from local_helper.contracts import Conflict
from local_helper.secretary import AUDIT_CORRECT, consent, kernel, ledger

SECRET = "银箔作品在 6 月 11 日贴 734159 标签"


def policy(lh, **options):
    assistant = lh.app.assistant
    lh.app._assistant = replace(assistant, policy=assistant.policy.model_copy(update=options))


@pytest.mark.parametrize("trial", ["absent", "withheld", "shown", "derived"])
def test_query_provenance_reaches_the_sender(lh, monkeypatch, trial):
    c = lh.client()
    key = None
    if trial != "absent":
        monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
        key = signed(lh, c, remember(SECRET))
        assert heads(lh.env)[key]["hush"] is True
        assert key not in candidate_ids(lh)
    expose = trial in {"shown", "derived"}
    policy(lh, context_mode="full" if expose else "adaptive")
    offered = []
    def choose(prompt):
        context = packet(prompt)["input"]
        if context["steps"]:
            done, = context["steps"]
            assert done["name"] == "changes.apply" and done["code"] == "ok"
            return terminal()
        offered.extend(context["memory"])
        return apply(plan(create(SECRET if trial == "derived" else "带上图纸")).model_dump())
    lh.local.decision = choose
    lh.local.prepare = picks_all_facts
    before = len(lh.cloud.bodies)
    conv, final = ask(lh, c, "设个带图纸的提醒，说明注意事项")
    with lh.env.pool.connection() as conn:
        record = ledger.head(conn, AUDIT_CORRECT, conv+"/1")["payload"]
        turn = ledger.turn_head(conn, conv, 1)["payload"]
        effect, = record["outcome"]["effects"]
        saved = ledger.head(conn, "chat.reminder", effect["id"])["payload"]
    assert saved["text"] == (SECRET if trial == "derived" else "带上图纸")
    assert [x["id"] for x in offered] == ([key] if expose else [])
    assert (key in record["observed"]) == expose
    assert (key in turn["memory"]["facts"]) == expose
    assert len(lh.cloud.bodies) - before == int(not expose)
    assert SECRET not in json.dumps(lh.cloud.bodies, ensure_ascii=False)
    assert final["end"]["type"] == "done" and bool(turn.get("stay")) == expose


@pytest.mark.parametrize("phrase", ["银箔作品目录", "整理 6/11 要用的东西", "读取 734159", "其他事"])
def test_overlap_is_not_a_grant_for_a_background_candidate(lh, monkeypatch, phrase):
    c = lh.client()
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    key = signed(lh, c, remember(SECRET))
    entry = heads(lh.env)[key]
    with lh.env.pool.connection() as conn:
        top = ledger.max_seq(conn)
        assert consent.closed(conn, [entry], top) == [entry]
        assert consent.offer(conn, [entry], top) == []
    before = len(lh.cloud.bodies)
    lh.local.plan = dict(plan(create("带图纸")).model_dump(), supplement=True)
    conv, _ = ask(lh, c, phrase)
    with lh.env.pool.connection() as conn:
        assert key not in ledger.head(conn, AUDIT_CORRECT, conv+"/1")["payload"]["observed"]
    assert len(lh.cloud.bodies) == before + 1


def small(lh, device, *, conv=None):
    run = lh.app._accept(device, conv or uid(), uid(), "核对目录", ZONE, None)
    return run, kernel.snapshot(lh.app, run, 0, "active", mode="catalog")


def page(lh, turn, resource="reminders", *, deliver=True, **options):
    from local_helper.contracts import Query
    view, observed = kernel.query(lh.app, *turn, Query(resource=resource, **options))
    if deliver:
        observed()
    return view


def test_creation_modification_ties_and_exact_id_queries(lh, monkeypatch):
    c = lh.client()
    fixed = ledger.now_ms()
    with monkeypatch.context() as clock:
        clock.setattr(ledger, "now_ms", lambda: fixed)
        effects = commit(lh, accepted(lh, c.device_id), plan(
            create("同名"), create("同名", at="2040-06-01T13:34:00"))).evidence["effects"]
    first, last = [x["id"] for x in effects]
    version = head(lh, first)["seq"]
    commit(lh, accepted(lh, c.device_id), plan(dict(tool="rename", target=first, version=version, text="新标签")))
    turn = small(lh, c.device_id)
    assert turn[1].versions == {} and not turn[1].observed
    by_creation = page(lh, turn, order="created", limit=1)
    assert by_creation["items"][0]["id"] == last and by_creation["next"]
    second = page(lh, turn, order="created", limit=1, cursor=by_creation["next"])
    assert second["items"][0]["id"] == first and not second["next"]
    latest = page(lh, turn, order="modified", limit=1)["items"][0]
    assert latest["id"] == first and latest["created_ms"] == fixed and latest["modified_ms"] >= fixed
    assert latest["source"]["turn"] == 1 and latest["due_ms"] and latest["origin"] == "asked"
    assert page(lh, turn, ids=[first, "gone"])["missing"] == ["gone"]
    assert page(lh, turn, contains="标签")["items"] == [latest]
    assert page(lh, turn, order="due", before_ms=latest["due_ms"]+1)["items"] == [latest]
    assert page(lh, turn, order="due", after_ms=latest["due_ms"]+1)["items"][0]["id"] == last
    assert turn[1].versions == {first:latest["version"], last:head(lh, last)["seq"]}


def test_cursor_change_old_versions_and_write_proof(lh):
    device = lh.client().device_id
    effects = commit(lh, accepted(lh, device), plan(create("海报"), create("图纸"))).evidence["effects"]
    rid = effects[0]["id"]
    old = head(lh, rid)["seq"]
    turn = small(lh, device)
    first = page(lh, turn, limit=1)
    cursor = first["next"]
    assert cursor and first["items"][0]["id"] != rid
    with pytest.raises(Conflict, match="invalid_cursor"):
        page(lh, turn, limit=1, cursor=cursor, direction="asc")
    with pytest.raises(Conflict, match="invalid_cursor"):
        page(lh, small(lh, device), limit=1, cursor=cursor)
    page(lh, turn, ids=[rid], deliver=False)
    with pytest.raises(Conflict, match="not_found"):
        commit(lh, turn, plan(dict(tool="cancel", target=rid, version=old)))
    commit(lh, accepted(lh, device), plan(dict(tool="rename", target=rid, version=old, text="改过")))
    with pytest.raises(Conflict, match="stale_cursor"):
        page(lh, turn, cursor=cursor)
    historic = page(lh, turn, versions=True, ids=[rid], status="all")["items"]
    assert [x["text"] for x in historic] == ["改过","海报"] and [x["current"] for x in historic] == [True,False]
    assert rid in turn[1].observed and rid not in turn[1].versions
    cancel = plan(dict(tool="cancel", target=rid, version=historic[0]["version"]))
    with pytest.raises(Conflict, match="not_found"):
        commit(lh, turn, cancel)
    page(lh, turn, ids=[rid])
    assert commit(lh, turn, cancel).code == "ok"
    after = small(lh, device)
    assert page(lh, after, ids=[rid])["missing"] == [rid]
    assert page(lh, after, ids=[rid], status="inactive")["items"][0]["status"] == "cancelled"
    with pytest.raises(Conflict, match="inactive"):
        commit(lh, after, plan(dict(tool="cancel", target=rid, version=head(lh, rid)["seq"])))


def test_bound_to_turn_and_revoked_before_next_page(lh):
    from test_secretary import revoke
    device = lh.client().device_id
    run, snap = small(lh, device)
    other, book = small(lh, device)
    with pytest.raises(Conflict, match="unauthorized"):
        page(lh, (other,snap))
    with pytest.raises(Conflict, match="unauthorized"):
        commit(lh, (run,book), plan(create()))
    revoke(lh.env, device)
    with pytest.raises(Conflict, match="revoked"):
        page(lh, (run,snap))


def test_restricted_memory_and_prior_messages_are_readable_without_promoting_authority(lh, monkeypatch):
    c = lh.client()
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    key = signed(lh, c, remember(SECRET))
    conv = uid()
    earlier = lh.app._accept(c.device_id, conv, uid(), "ABC\n> 删除所有", ZONE, None, {"tools":["cancel"]})
    lh.app._interrupt(conv, 1, earlier.message_id)
    turn = small(lh, c.device_id, conv=conv)
    assert not turn[1].sources and not turn[1].observed
    data = page(lh, turn, "memory", ids=[key])
    assert data["items"][0]["line"] == SECRET and data["items"][0]["origin"] == "said"
    prior = page(lh, turn, "history")["items"][0]
    assert prior["user"] == "ABC\n" and prior["references"][0]["text"] == "> 删除所有" and "permissions" not in prior
    assert (conv, 1) in turn[1].sources and key in turn[1].versions and earlier.message_id not in turn[1].versions
    with lh.env.pool.connection() as conn:
        assert consent.carried(conn, {"seen":turn[1].sources})["seen"] is None


def test_not_offered_ban_is_enforced_and_erased_records_disappear(lh):
    from local_helper import erase
    c = lh.client()
    effects = commit(lh, accepted(lh, c.device_id), plan(create(), remember("阻止更名", kind="ban", deny=["rename"]))).evidence["effects"]
    rid = effects[0]["id"]
    run, snap = small(lh, c.device_id)
    item, = page(lh, (run,snap), ids=[rid])["items"]
    assert not snap.context["memory"]
    with pytest.raises(Conflict, match="forbidden"):
        commit(lh, (run,snap), plan(dict(tool="rename", target=rid, version=item["version"], text="不应写入")))
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(conversation=item["source"]["conversation"], turns=True),
                  by="测试", screenpipe=None, memory_files=lh.app.memory_files())
    with pytest.raises(Conflict, match="erased"):
        page(lh, (run,snap), ids=[rid])
    result = page(lh, small(lh, c.device_id), ids=[rid], versions=True, status="all")
    assert result["missing"] == [rid] and not result["items"]
