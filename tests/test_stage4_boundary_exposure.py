"""A4 independent four-way provenance check via a signed turn and a simulated final sender."""
import json

import pytest

from decision_fixture import apply, call, packet, terminal
from test_agent_kernel import create, head, lh, plan
from test_authority import remember
from test_secretary_memory import ask, heads, picks_all_facts
from test_stage3_memory import candidate_ids, signed
from test_stage4_retrieval import policy
from local_helper.secretary import AUDIT_CORRECT, ledger


PRIVATE = "9月18日编号 864215 的内部柜号是红槐"
REQUEST = "提醒我核实 9月18日的单号 864215，补充说明"


@pytest.mark.parametrize("mode", ["absent", "unread", "offered", "derived"])
def test_private_overlap_through_actual_page_and_sender(lh, monkeypatch, mode):
    c = lh.client()
    key = None
    if mode != "absent":
        monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
        key = signed(lh, c, remember(PRIVATE))
        assert heads(lh.env)[key]["hush"] is True and key not in candidate_ids(lh)
    policy(lh, context_mode="adaptive")
    delivered = mode in {"offered", "derived"}
    proposed = PRIVATE if mode == "derived" else "核对单号"
    calls = []

    def choose(prompt):
        context = packet(prompt)["input"]
        if context["steps"] and context["steps"][-1]["name"] == "changes.apply":
            assert context["steps"][-1]["code"] == "ok"
            return terminal()
        calls.append(context)
        assert not context["memory"]
        if delivered and "page" not in context:
            return call("catalog.read", dict(resource="memory", contains="864215", limit=1))
        return apply(plan(create(proposed)).model_dump())

    lh.local.decision = choose
    lh.local.prepare = picks_all_facts
    start = len(lh.cloud.bodies)
    conv, answer = ask(lh, c, REQUEST)
    with lh.env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
        turn = ledger.turn_head(conn, conv, 1)["payload"]
    assert PRIVATE not in json.dumps(calls[0], ensure_ascii=False)
    assert len(calls) == 1 + int(delivered)
    assert [s["name"] for s in turn["steps"]] == ["catalog.read"] * int(delivered) + ["changes.apply"]
    if delivered:
        item, = calls[1]["page"]["items"]
        assert item["id"] == key and item["line"] == PRIVATE
    assert (key in audit["observed"]) is delivered
    assert [x["result"]["code"] for x in audit["found"]] == (["read", "ok"] if delivered else ["ok"])
    effect, = audit["outcome"]["effects"]
    assert head(lh, effect["id"])["payload"]["text"] == proposed
    assert len(lh.cloud.bodies) - start == int(not delivered)
    assert "红槐" not in json.dumps(lh.cloud.bodies, ensure_ascii=False)
    assert answer["end"]["type"] == "done" and bool(turn.get("stay")) is delivered
