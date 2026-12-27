"""A locally stored reminder is shared state. It is not a grant on that record."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from stage5_service import Venue
from test_stage5_replay import FIRST, ORDER, issue, proposed

from local_helper import local_tools
from local_helper.execution import Kernel

CREATE, LIST, EDIT = "reminders.create", "reminders.list", "reminders.rename"
AT = dict(at="2041-09-18T12:35:00", zone="UTC", repeat=None, until=None)


def installed(env, venue):
    tools = [*local_tools.tools(env.ctx.blobs), *venue.tools("alpha", "beta")]
    return Kernel(env.pool, env.http.app.state.settings, tools, guard=local_tools.guard)


def test_discovered_private_memory_blocks_an_already_approved_provider(env):
    venue = Venue()
    _, token = issue(env, [FIRST, "memory.write", "memory.list"])
    c = installed(env, venue).client(token)
    key = proposed(env, c, token)
    # The private fact did not exist at approval. A different client receives it before dispatch.
    second = installed(env, venue).client(token)
    line = "模拟入场代号 澄水-74"
    made = second.call("memory.write", {"kind": "fact", "line": line, "section": "其他"})
    assert made.state == "confirmed", made
    page = second.call("memory.list", {"ids": [made.data["id"]]})
    assert page.state == "confirmed" and [x["line"] for x in page.data["items"]] == [line], page
    rejected = c.call(FIRST, ORDER, key)
    assert rejected.code == "local_only" and not venue.requests, rejected
    assert not env.scalar("SELECT EXISTS(SELECT FROM tool_operations o WHERE to_jsonb(o)::text LIKE %s)", f"%{line}%")


def test_same_local_operation_concurrently_then_edit_from_another_credential(env):
    venue = Venue()
    kernel = installed(env, venue)
    _, token = issue(env, [CREATE, LIST, EDIT])
    _, alternate = issue(env, [LIST, EDIT])
    number, start = str(uuid4()), Barrier(2, timeout=5)
    request = dict(text="预留后跟场地核实", schedule=AT)

    def create():
        client = installed(env, venue).client(token)
        start.wait()
        return client.call(CREATE, request, number)

    with ThreadPoolExecutor(2) as threads:
        runs = [threads.submit(create) for _ in range(2)]
    states = sorted(r.result().state for r in runs)
    assert states in (["confirmed", "running"], ["confirmed", "confirmed"]), [r.result() for r in runs]
    original = kernel.client(token)
    result = original.result(number)
    assert result.state == "confirmed" and result.replayed, result
    target, version = result.data["id"], result.data["version"]
    assert len(original.call(LIST, {}).data["items"]) == 1
    assert original.call(CREATE, request, number).data == result.data
    # The alternate client must get its own delivery before using the otherwise correct version.
    peer = kernel.client(alternate)
    rename = dict(target=target, version=version, text="核验场地回执")
    assert peer.result(number).code == "not_found"
    assert peer.call(EDIT, rename).code == "not_found"
    first, = peer.call(LIST, {"ids": [target]}).data["items"]
    assert first["version"] == version and first["text"] == request["text"]
    assert peer.call(EDIT, rename).state == "confirmed"
    old = original.call(EDIT, {**rename, "text": "不应覆盖"})
    assert old.code == "stale" and old.retryable
    last, = installed(env, venue).client(token).call(LIST, {}).data["items"]
    assert last["text"] == rename["text"] and last["version"] != version and last["id"] == target
    # The client reads the committed ledger. A separate projection worker serves the reminder scheduler.
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'chat.reminder' AND ext_id = %s", target) == 2
    env.project()
    assert env.scalar("SELECT count(*) FROM chat_reminders") == 1
    assert env.scalar("SELECT text FROM chat_reminders WHERE reminder_id=%s", target) == rename["text"]
    assert env.scalar("SELECT count(*) FROM chat_turns") == 0
