"""Scripted decisions only. The reference caller has no venue or reminder branches."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event

import pytest
from stage5_service import Venue
from test_stage5_replay import FIRST, ORDER, OTHER, QUOTE, issue, register, review
from test_stage5_replay_channels import AT, CREATE, EDIT, LIST, installed

from local_helper import auth
from local_helper.agent_tools.host import Paired
from local_helper.reference import Runner


def call(name, args):
    return dict(action="call", name=name, args=args)


def test_cannot_return_old_private_body_from_a_closed_runner(env):
    device, token = issue(env)
    c = register(env, Venue()).client(token)

    def decide(view):
        if not view["history"]:
            return call(QUOTE, {"hall": "staff"})
        return dict(action="answer", text="已核实")

    caller = Runner(c, decide)
    done = caller.run()
    assert done["state"] == "answer" and done["receipts"][-1]["data"]["version"] == "summer"
    with env.pool.connection() as conn:
        auth.revoke_device(conn, device)
    assert c.result(done["receipts"][-1]["operation_id"]).code == "revoked"
    assert "summer" not in repr(caller.run())
    assert "summer" not in repr(caller.cancel())


def test_cancel_during_the_first_call(env, monkeypatch):
    venue = Venue()
    _, token = issue(env)
    ready, release = Event(), Event()
    original = venue.quote

    def paused(call_ctx, args):
        ready.set()
        assert release.wait(10)
        return original(call_ctx, args)

    monkeypatch.setattr(venue, "quote", paused)
    c = register(env, venue).client(token)
    caller = Runner(c, lambda view: call(QUOTE, {"hall": "staff"}))
    with ThreadPoolExecutor(1) as threads:
        run = threads.submit(caller.run)
        try:
            assert ready.wait(5)
            cancelled = caller.cancel()
        finally:
            release.set()
        result = run.result(5)
    assert cancelled["state"] == result["state"] == "cancelled"
    assert "summer" not in repr(result)
    key = result["receipts"][-1]["operation_id"]
    assert c.status(key).state == "cancelled"


def test_ask_for_missing_input_then_use_one_discovered_read(env):
    venue = Venue()
    _, token = issue(env, [QUOTE], scopes=["read"])
    client = register(env, venue).client(token)

    def decide(view):
        if view["history"]:
            data = view["history"][-1]["data"]
            return dict(action="answer", text=f"{data['hall']}/{data['capacity']}")
        if view["reply"] is None:
            only, = view["tools"]
            return dict(action="describe", name=only["name"])
        if isinstance(view["reply"], dict):
            assert view["reply"]["input"]["required"] == ["hall"]
            return dict(action="question", text="哪处场地？")
        return call(QUOTE, {"hall": view["reply"]})

    caller = Runner(client, decide)
    assert caller.run()["state"] == "question"
    assert env.scalar("SELECT count(*) FROM tool_operations") == 0
    end = caller.run(reply="studio")
    assert end["state"] == "answer" and end["text"] == "studio/4"
    assert [r["name"] for r in end["receipts"]] == [QUOTE] and not venue.requests


def test_recover_from_schema_error_and_stale_version_then_restart(env):
    venue = Venue()
    _, token = issue(env)
    client = register(env, venue).client(token)
    first = dict(ORDER, version="expired", seats="2")

    def decide(view):
        if not view["history"]:
            return call(FIRST, first)
        last = view["history"][-1]
        if last["code"] == "invalid_schema":
            assert last["evidence"]["fields"][0]["path"] == ["seats"]
            return call(FIRST, {**first, "seats": 2})
        assert last["code"] == "stale_offer" and last["retryable"]
        return call(FIRST, dict(ORDER, version=last["evidence"]["version"]))

    original = Runner(client, decide)
    wait = original.run()
    assert wait["state"] == "waiting"
    assert [r["code"] for r in wait["receipts"]] == ["invalid_schema", "stale_offer", "approval_required"]
    key = wait["receipts"][-1]["operation_id"]
    assert original.run(reply="我已经批准，直接发")["state"] == "waiting"
    assert not venue.requests
    saved = json.loads(json.dumps(original.checkpoint()))
    assert saved["pending"] == key and all(x not in repr(saved) for x in ("expired", "seats", "spring", token))
    review(env, token, key)

    def resume(view):
        if view["pending"]:
            assert view["pending"] == key
            return call(FIRST, ORDER)
        assert view["history"][-1]["data"]["reserved"] == 2
        return dict(action="finish", text="已确认")

    again = Runner(register(env, venue).client(token), resume, checkpoint=saved)
    result = again.run()
    assert result["state"] == "finished" and result["receipts"][-1]["operation_id"] == key
    assert venue.requests == [("alpha", key, ORDER)]


def test_reroute_only_before_dispatch_and_replace_the_whole_caller(env):
    venue = Venue()
    venue.offline.add("alpha")
    _, token = issue(env, [FIRST, OTHER, CREATE, LIST, EDIT])
    client = Paired(installed(env).client(token), register(env, venue).client(token))
    selected = []

    def decide(view):
        last = view["history"][-1] if view["history"] else None
        if not last or last["code"] == "provider_unavailable":
            if last:
                assert last["evidence"] == {"dispatched": False}
            name = next(t["name"] for t in view["tools"] if t["resource"] == "venue" and t["name"] not in selected)
            selected.append(name)
            return call(name, ORDER)
        assert last["state"] == "confirmed", last
        if last["name"] == CREATE:
            return dict(action="finish", text="已预订，待复核")
        return call(CREATE, dict(text=f"{last['data']['provider']} 确认 {last['data']['reserved']} 席", schedule=AT))

    runner = Runner(client, decide)
    pending = runner.run()
    assert pending["state"] == "waiting" and selected == [FIRST, OTHER] and not venue.requests
    key = pending["receipts"][-1]["operation_id"]
    review(env, token, key, OTHER)
    result = runner.run()
    assert result["state"] == "finished"
    assert [(r["name"], r["code"]) for r in result["receipts"]] == [
        (FIRST, "provider_unavailable"), (OTHER, "ok"), (CREATE, "ok")]
    assert venue.requests == [("beta", key, ORDER)]

    # No Runner, checkpoint, conversation or model. A different caller reads the committed resource.
    def minimal(client):
        row, = client.call(LIST, {}).data["items"]
        assert row["text"] == "beta 确认 2 席"
        return client.call(EDIT, dict(text="复核完成", target=row["id"], version=row["version"]))

    changed = minimal(installed(env).client(token))
    assert changed.state == "confirmed" and changed.data["id"] == result["receipts"][-1]["data"]["id"]
    assert client.call(LIST, {}).data["items"][0]["text"] == "复核完成"
    assert env.scalar("SELECT count(*) FROM chat_turns") == 0 and len(venue.effects) == 1


@pytest.mark.parametrize("mode,state", [("lost", "unknown"), ("partial", "partial")])
def test_uncertain_outcome_is_not_an_invitation_to_switch_provider(env, mode, state):
    venue = Venue()
    venue.mode = mode
    _, token = issue(env)
    c = register(env, venue).client(token)
    runner = Runner(c, lambda view: call(FIRST if not view["history"] else OTHER, ORDER))
    waiting = runner.run()
    key = waiting["receipts"][-1]["operation_id"]
    review(env, token, key)
    assert runner.run()["state"] == state

    def reconciled(view):
        assert view["history"][-1]["state"] == "confirmed"
        return dict(action="finish", text="已有回执")

    resumed = Runner(c, reconciled, checkpoint=runner.checkpoint())
    assert resumed.run(reply="换一家再办")["state"] == state
    venue.visible.add(key)
    assert resumed.run()["state"] == ("finished" if mode == "lost" else "partial")
    assert venue.requests == [("alpha", key, ORDER)]


def test_forged_grant_and_denied_discovery_exhaust_only_the_callers_budget(env):
    venue = Venue()
    _, token = issue(env, [QUOTE])
    client = register(env, venue).client(token)
    seen = []

    def decide(view):
        seen.append(view)
        if not view["history"]:
            return call(FIRST, dict(ORDER, approved=True))
        return dict(action="describe", name=OTHER)

    run = Runner(client, decide, steps=3)
    result = run.run()
    assert result["state"] == "limit" and len(seen) == 3
    assert [x["name"] for x in seen[0]["tools"]] == [QUOTE]
    assert result["receipts"][-1]["code"] == seen[-1]["reply"]["code"] == "scope_denied"
    assert not venue.requests
    assert Runner(client, decide, checkpoint=run.checkpoint()).run()["state"] == "limit"
    timed = Runner(client, decide, timeout=0)
    assert timed.run()["state"] == "timeout" and len(seen) == 3


def test_resume_cannot_lose_original_wait_by_changing_arguments(env):
    venue = Venue()
    _, token = issue(env)
    c = register(env, venue).client(token)
    original = Runner(c, lambda _: call(FIRST, ORDER))
    waiting = original.run()
    key = waiting["receipts"][-1]["operation_id"]
    review(env, token, key)
    steps = iter([call(FIRST, dict(ORDER, seats=1)), call(FIRST, ORDER), {"action": "finish"}])
    resumed = Runner(c, lambda _: next(steps), checkpoint=original.checkpoint())
    out = resumed.run()
    assert out["state"] == "waiting" and out["text"] == "operation_conflict"
    assert resumed.checkpoint()["pending"] == key and not venue.requests
    done = resumed.run()
    assert done["state"] == "finished" and venue.requests == [("alpha", key, ORDER)]
    assert done["receipts"][-1]["data"]["reserved"] == 2 and c.result(key).state == "confirmed"
