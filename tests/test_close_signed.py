"""The normal encrypted endpoint, isolated model transport, real database and no cloud requests."""
from __future__ import annotations

import pytest
from decision_fixture import call, packet, terminal
from stage5_service import Venue
from test_agent_kernel import create
from test_secretary import Lh, uid
from test_stage5_replay import FIRST, ORDER, QUOTE, issue, review

from local_helper import operations, runtime
from local_helper.agent_tools.host import Host
from local_helper.tool_schema import Tool
from local_helper.contracts import Contract, Reply
from local_helper.reference import Runner
from local_helper.secretary import ledger
from local_helper.secretary.client import follow
from local_helper.agent_tools.signed import Services


class Tile(Contract):
    index: int


class Reading(Contract):
    pigment: str


SAMPLE = "synthetic.tile"
MARK = "合成钴蓝"


def fixture(env, tmp_path, *, venue=None):
    services = Services()
    h = Lh(env, tmp_path, services=services)
    phone = h.client()
    venue = venue or Venue()
    seen = []

    def lookup(ctx, item):
        ctx.require(str(item.index))
        seen.append(item.index)
        return Reading(pigment=MARK)

    tile = Tool(SAMPLE, "Read a test tile", Tile, Reading, lookup,
                          resource="synthetic", errors={}, evidence=("pigment",))
    device, token = issue(env, tools=[SAMPLE, FIRST, QUOTE], device=phone.device_id)
    services.bind(device, token, tools=[tile, *venue.tools("alpha")])
    return h, phone, token, venue, seen


@pytest.fixture
def desk(env, tmp_path):
    setup = fixture(env, tmp_path)
    try:
        yield setup
    finally:
        setup[0].stop()


def record(h, conv, turn=1):
    with h.env.pool.connection() as conn:
        return ledger.turn_head(conn, conv, turn)["payload"]


def propose(desk, moves, *, scope=None, conv=None, mid=None, text="请核对合成样本"):
    h, c, *_ = desk
    seen = []
    conv, mid = conv or uid(), mid or uid()

    def choose(prompt):
        data = packet(prompt)["input"]
        seen.append(data)
        move = moves[len(seen) - 1]
        return move(data) if callable(move) else move

    h.local.decision = choose
    result = follow(c.send(conv, mid, text, scope=scope))
    assert len(seen) == len(moves), result["end"]
    return conv, mid, seen, result


@pytest.mark.parametrize("move,segment", [
    (terminal("answer", text="合成数据为 3 项。"), "answer"),
    (terminal("question", text="需要哪一组？"), "clarification"),
])
def test_direct_terminal_and_sync_require_one_decision(desk, move, segment):
    h, c, *_ = desk
    conv, mid, _, result = propose(desk, [move])
    assert result["end"]["type"] == "done"
    obj = result["end"]["message"]
    assert move["text"] in result["text"] == obj["text"]
    assert obj["parts"] == [segment]
    replay = follow(c.send(conv, mid, "请核对合成样本"))
    assert replay["text"] == result["text"] == record(h, conv)["answer"]
    via_sync = [i["message"] for i in c.sync()["items"] if i["type"] == "message"
                and i["message"]["id"] == obj["id"]]
    assert via_sync == [obj]
    assert len(h.local.decisions) == 1 and not h.cloud.bodies


def test_unlisted_service_repair_and_evidence(desk):
    h, c, token, _, seen = desk

    def inspect(data):
        assert SAMPLE in data["tools"] and FIRST not in data["tools"]
        return terminal("describe", name=SAMPLE)

    def invalid(data):
        desc = data["description"]
        assert desc["input"]["required"] == ["index"] and desc["output"]["required"] == ["pigment"]
        return call(SAMPLE, {"index": "not typed"})

    def correct(data):
        no, = data["steps"]
        assert no["state"] == "failed" and no["code"] == "invalid_schema" and not seen
        assert no["evidence"]["fields"][0]["path"] == ["index"]
        return call(SAMPLE, {"index": 9})

    def answer(data):
        assert seen == [9] and data["steps"][1]["data"]["pigment"] == MARK
        return terminal("answer", text="已核对样本。")

    scope = dict(tools=[], capabilities=[SAMPLE])
    conv, mid, views, result = propose(desk, [inspect, invalid, correct, answer], scope=scope)
    assert result["end"]["type"] == "done" and "已核对样本" in result["text"]
    assert result["end"]["message"]["parts"] == ["answer"]
    again = follow(c.send(conv, mid, "请核对合成样本", scope=scope))
    assert again["text"] == result["text"] and seen == [9] and not h.cloud.bodies
    rec = record(h, conv)
    assert len(rec["usage"]["decide"]) == len(views) == 4
    assert [s["state"] for s in rec["steps"]] == ["failed", "confirmed"]
    assert token not in str(rec) and MARK not in str(rec)
    key = rec["steps"][-1]["operation_id"]
    assert c.operation(key)["state"] == "confirmed"
    assert h.client().operation(key)["state"] == "failed"


def test_catalog_and_batch_share_observed_versions(desk):
    h, c, _, _, _ = desk
    moves = [
        call("personal.search", {"keywords": ["合成"], "from": None, "to": None}),
        call("changes.apply", {"actions": [
            create("合成清点"),
            dict(tool="remember", kind="fact", line="合成颜色为青", section="其他", values=[],
                 replaces=None, version=None, starts=None, ends=None),
        ]}),
        call("catalog.read", {"resource": "memory", "limit": 1}),
        call("catalog.read", {"resource": "reminders", "limit": 1}),
        terminal("finish"),
    ]
    conv, _, views, result = propose(desk, moves, scope=dict(tools=["remember", "remind"], local_only=True))
    assert result["end"]["type"] == "done", result["end"]
    rec = record(h, conv)
    assert [s["code"] for s in rec["steps"]] == ["ok", "ok", "read", "read"]
    reminder, fact = rec["steps"][1]["effects"]
    assert views[-2]["page"]["items"][0]["id"] == fact["id"]
    assert views[-1]["page"]["items"][0]["id"] == reminder["id"]
    assert c.memory()[0]["line"] == "合成颜色为青"
    assert "合成清点" in result["text"] and h.scalar("SELECT count(*) FROM chat_reminders") == 1
    assert not h.cloud.bodies


def wait_for_approval(desk):
    moves = [call(FIRST, ORDER)]
    conv, mid, _, result = propose(desk, moves)
    message = result["end"]["message"]
    op, = message["operations"]
    assert op["name"] == FIRST and op["state"] == "waiting"
    assert message["parts"] == ["incomplete"] and "等待授权" in message["text"]
    return conv, mid, op["operation_id"]


@pytest.mark.parametrize("outcome", ["cancel", "revoke", "approve", "lost", "partial"])
def test_signed_approval_restart_and_reconciliation(env, tmp_path, outcome):
    setup = fixture(env, tmp_path)
    h, phone, token, venue, _ = setup
    try:
        conv, mid, key = wait_for_approval(setup)
        assert not venue.requests
        replay = follow(phone.send(conv, mid, "请核对合成样本"))
        assert replay["end"]["message"]["operations"][0]["operation_id"] == key
        assert not venue.requests and len(h.local.decisions) == 1
        if outcome == "cancel":
            assert phone.operation(key, "cancel")["state"] == "cancelled"
        else:
            review(env, token, key)
    finally:
        h.stop()

    services = Services()
    services.bind(phone.device_id, token, tools=venue.tools("alpha"))
    after = Lh(env, tmp_path, services=services)
    try:
        phone.url = after.url
        phone.hello()
        if outcome == "revoke":
            with env.pool.connection() as conn:
                operations.grant(conn, token, tools=[QUOTE], local_only=False)
            assert phone.operation(key, "resume", args=ORDER)["state"] == "failed"
            assert not venue.requests
            return
        if outcome == "cancel":
            assert phone.operation(key, "resume", args=ORDER)["state"] == "cancelled"
            assert not venue.requests
            return
        assert phone.operation(key, "resume", args=dict(ORDER, seats=1))["code"] == "operation_conflict"
        assert not venue.requests
        venue.mode = outcome
        expected = {"lost": "unknown", "partial": "partial", "approve": "confirmed"}[outcome]
        for _ in range(2):
            assert phone.operation(key, "resume", args=ORDER)["state"] == expected
        assert len(venue.requests) == 1 and len(venue.effects) == 1
        if outcome == "lost":
            venue.visible.add(key)
            assert phone.operation(key, "result")["state"] == "confirmed"
        assert len(venue.requests) == 1 and not after.cloud.bodies and not after.local.decisions
    finally:
        after.stop()


def test_default_model_callback_uses_the_same_runner(env):
    venue = Venue()
    _, token = issue(env)
    client = Host(env.pool, venue.tools()).client(token)

    class Transport:
        def __init__(self):
            self.calls = []

        def infer(self, request, abort):
            self.calls.append(request.task)
            view = packet(request.prompt)["input"]
            assert QUOTE in view["tools"] and request.task == "decide"
            if not view["steps"]:
                return Reply(call(QUOTE, {"hall": "loft"}))
            assert view["steps"][0]["data"]["version"] == "spring"
            return Reply(terminal("answer", text="核对完成"))

    model = Transport()
    out = Runner(client, assistant=runtime.configured(model, "isolated", url=None), context={"user": "核对"}).run()
    assert out["state"] == "answer" and out["text"] == "核对完成"
    assert model.calls == ["decide"] * 2 and venue.reads == [{"hall": "loft"}]


def test_existing_service_grant_can_offer_agent_time_tool_without_mail_or_browser(desk, env):
    h, c, token, *_ = desk
    h.app.services.bind(c.device_id, token)
    with env.pool.connection() as conn:
        operations.grant(conn, token, tools=["time.convert"], local_only=True)
    moves = [
        call("time.convert", dict(at="2040-01-15T15:05:00", zone="Asia/Shanghai", to="UTC")),
        terminal("answer", text="本机换算完成。"),
    ]
    _, _, views, result = propose(desk, moves, scope=dict(tools=[], local_only=True, capabilities=["time.convert"]))
    assert result["end"]["type"] == "done" and not h.cloud.bodies
    assert "time.convert" in views[0]["tools"] and SAMPLE not in views[0]["tools"]
    assert views[1]["steps"][0]["data"]["utc"].startswith("2040-01-15T07:05:00")


def test_invalid_optional_provider_cannot_disable_local_work(desk, env):
    h, c, token, _, seen = desk
    h.app.services.bind(c.device_id, token + "invalid")
    _, _, views, result = propose(desk, [
        call("changes.apply", {"actions": [create("本机登记")]}), terminal("finish")])
    assert result["end"]["type"] == "done" and "本机登记" in result["text"]
    assert SAMPLE not in views[0]["tools"] and views[0]["provider_error"] == "revoked"
    assert not seen and h.scalar("SELECT count(*) FROM chat_reminders") == 1


def test_later_search_cannot_hide_earlier_evidence_from_erasure(desk, env):
    from datetime import datetime, timezone
    from conftest import note
    from local_helper import erase
    from test_secretary_erase import preview, run

    h, _, *_ = desk
    first, last = "合成蓝釉柯木", "合成茶具云雀"
    env.w.upload([note("tile-a", first), note("tile-b", last, t="2026-12-03T08:00:00")])
    env.project()

    def search(word, day):
        return call("personal.search", {"keywords": [word], "from": f"2026-12-0{day}T00:00:00Z",
                                         "to": f"2026-12-0{day+1}T00:00:00Z"})

    conv, _, views, result = propose(desk, [
        search(first, 1), search(last, 3), terminal("answer", text="第一份是" + first),
    ], scope=dict(tools=[], local_only=True))
    assert first in views[1]["materials"] and last in views[2]["materials"] and first not in views[2]["materials"]
    assert first in result["text"]
    saved = record(h, conv)
    assert len(saved["read_refs"]) == 2 and len(saved["found"]) == 1
    assert all(set(x) == {"seq", "kind", "t"} for x in saved["read_refs"])
    scope = erase.Scope(datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc),
                        source="iphone:notes", turns=True)
    assert preview(env, scope)["turns"]["referencing"] == 1
    run(env, h, scope)
    assert env.scalar("SELECT count(*) FROM records WHERE payload::text LIKE %s", f"%{first}%") == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind='note' AND payload->>'text'=%s", last) == 1
