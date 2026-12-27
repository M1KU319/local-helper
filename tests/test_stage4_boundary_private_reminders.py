"""A private reminder must affect an unrelated signed turn only after delivery."""
import json

import pytest

from decision_fixture import apply, call, packet, terminal
from test_agent_kernel import create, head, lh, plan, uid
from test_secretary import LOCAL_ANSWER
from test_stage4_retrieval import policy
from test_stage4_sources import audit, send
from local_helper.secretary import AUDIT_ASKED, consent, ledger


FIRST = "复核青铜拓片"
SECOND = "归还柳木船桨"
REQUEST = "请提醒我归还柳木船桨。另外，夜渡的末班船是什么时候？"
ANSWER = "还没有末班船的记录。"


@pytest.mark.parametrize("case", ["absent", "public", "private", "unread", "read"])
def test_cross_conversation_reminder(lh, request, case):
    c, first, second = lh.client(), uid(), uid()
    lh.local.answers[LOCAL_ANSWER] = dict(points=[], open=[], answer=ANSWER)
    rid = None
    if case != "absent":
        private = case != "public"
        lh.local.plan = plan(create(FIRST)).model_dump()
        lh.cloud.answers.append([ANSWER])
        scope = dict(tools=["remind"], local_only=private)
        send(c, first, uid(), "请提醒我复核青铜拓片", scope)
        rid = audit(lh, first)["outcome"]["effects"][0]["id"]
        with lh.env.pool.connection() as conn:
            assert bool(ledger.turn_head(conn, first, 1)["payload"].get("stay")) is private
        assert head(lh, rid)["payload"]["text"] == FIRST
        if private:
            assert not lh.cloud.bodies

    policy(lh, context_mode="catalog" if case in {"unread", "read"} else "adaptive")
    prompts = []
    def choose(prompt):
        context = packet(prompt)["input"]
        if context["steps"] and context["steps"][-1]["name"] == "changes.apply":
            assert context["steps"][-1]["code"] == "ok"
            return terminal()
        prompts.append(context)
        if case == "read" and len(prompts) == 1:
            return call("catalog.read", dict(resource="reminders", contains="青铜", limit=1))
        return apply(plan(create(SECOND)).model_dump())

    lh.local.decision = choose
    # The outgoing preparation claims no use of any material, regardless of actual delivery.
    lh.local.prepare = dict(materials=[], question=REQUEST, entities=[])
    lh.cloud.answers.append([ANSWER])
    start = len(lh.cloud.bodies)
    result = send(c, second, uid(), REQUEST)
    record = audit(lh, second)
    with lh.env.pool.connection() as conn:
        turn = ledger.turn_head(conn, second, 1)["payload"]
    effect, = record["outcome"]["effects"]
    saved = head(lh, effect["id"])["payload"]
    assert saved["text"] == SECOND and effect["id"] != rid
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1 + int(rid is not None)
    sent = lh.cloud.bodies[start:]
    first_view = json.dumps(prompts[0], ensure_ascii=False)
    source = (first, 1)
    actual = dict(sent=len(sent), initial=FIRST in first_view, observed=rid in record["observed"],
                  inherited=source in consent.unpack(saved["seen"]), stay=bool(turn.get("stay")))
    request.node.user_properties.append(("reminder_provenance", json.dumps(actual)))
    assert FIRST not in json.dumps(sent, ensure_ascii=False)
    assert len(prompts) == 1 + int(case == "read")
    assert [s["name"] for s in turn["steps"]] == ["catalog.read"] * int(case == "read") + ["changes.apply"]
    if case == "read":
        item, = prompts[1]["page"]["items"]
        assert (item["id"], item["text"]) == (rid, FIRST)
    visible = case in {"public", "read"}
    assert actual == dict(sent=int(case != "read"), initial=case == "public", observed=visible,
                          inherited=visible, stay=case == "read")
    assert (source in consent.unpack(audit(lh, second, kind=AUDIT_ASKED)["seen"])) is visible
    assert (second, 1) in consent.unpack(saved["seen"])
    assert ANSWER in result["end"]["message"]["text"]
