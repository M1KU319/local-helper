"""Write evidence is scoped to a signed turn and begins only at actual delivery."""
import json

import pytest
from decision_fixture import apply, call, packet, terminal
from privacy_decision import LOCAL

from test_agent_kernel import accepted, commit, create, head, lh, plan, uid
from test_stage3_actions import counts
from test_stage4_budget import rename
from test_stage4_followup_budget import seed
from test_stage4_sources import audit, send
from test_stage4_workflow import saved
from test_stage4_retrieval import policy

from local_helper import inference, runtime
from local_helper.contracts import Reply
from local_helper.secretary import AUDIT_ASKED, REMINDER, consent
from local_helper.secretary.client import follow


def exposed(sources):
    return {s.seq for s in consent.unpack(sources) if isinstance(s, consent.Used) and s.kind == REMINDER}


@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "concurrent-version"])
def test_catalog_read_is_evidence_across_batches_of_one_signed_message(lh, changed, request):
    c, origin, conv, mid = lh.client(), uid(), uid(), uid()
    original, concurrent = "合成私密藏书", "另一台设备改过的藏书"
    lh.local.plan = plan(create(original)).model_dump()
    send(c, origin, uid(), "在本机保存这条提醒", dict(tools=["remind"], local_only=True))
    rid = audit(lh, origin)["outcome"]["effects"][0]["id"]
    start = head(lh, rid)
    assert saved(lh, origin)["stay"] and not lh.cloud.bodies
    pages, writes, decisions = [], [], []
    policy(lh, context_mode="catalog", retries=1, auto_followup=False)

    def choose(prompt):
        data = packet(prompt)
        context = data["input"]
        assert not context["reminders"]
        steps = context["steps"]
        decisions.append(steps)
        if not steps or steps[-1]["code"] == "stale":
            return call("catalog.read", dict(resource="reminders", ids=[rid]))
        if page := context.get("page"):
            row, = page["items"]
            assert row["id"] == rid
            pages.append(row)
        if len(steps) == 1:
            # Deliberately commit an empty first transaction. It cannot modify the
            # source or obtain additional permission for the second transaction.
            return apply(plan().model_dump())
        if steps[-1]["code"] == "ok":
            if steps[-1]["evidence"]["batch"] == 2:
                return terminal()
            if changed:
                other = dict(tool="rename", target=rid, version=start["seq"], text=concurrent)
                commit(lh, accepted(lh, c.device_id), plan(other))
        item = pages[-1]
        writes.append(item["version"])
        return apply(rename(item, item["text"]+"（已核实）"))

    lh.local.decision = choose
    lh.local.prepare = dict(materials=[], question="说明核对方式", entities=[])
    lh.cloud.answers.append(["不应外发"])
    scope = dict(tools=["rename"], targets=[rid])
    question = "读出指定提醒，再按它的当前标题加核对标记，并附加说明。"
    result = send(c, conv, mid, question, scope)
    assert send(c, conv, mid, question, scope)["text"] == result["text"]
    turn, record = saved(lh, conv), audit(lh, conv)
    codes = [x["result"]["code"] for x in record["found"]]
    request.node.user_properties.append(("codes", json.dumps(codes)))
    assert codes == (["read", "ok", "stale", "read", "ok"] if changed else ["read", "ok", "ok"])
    assert len(decisions) == len(codes) + 1 and record["observed"] == [rid]
    assert [s["code"] for s in decisions[-1]] == codes
    assert [p["version"] for p in pages] == writes and writes[0] == start["seq"]
    assert [p["text"] for p in pages] == ([original, concurrent] if changed else [original])
    if changed:
        assert writes[1] > writes[0]
    updated = head(lh, rid)
    assert counts(lh, rid) == (2 + int(changed), 1 + int(changed))
    assert updated["payload"]["text"] == pages[-1]["text"]+"（已核实）"
    assert updated["payload"]["text"] in result["text"] and rid in result["text"]
    assert turn["answered_by"] == "local" and turn["stay"] and not lh.cloud.bodies
    for sources in (turn["note_from"], audit(lh, conv, kind=AUDIT_ASKED)["seen"], updated["payload"]["seen"]):
        assert (origin, 1) in consent.unpack(sources) and set(writes) <= exposed(sources)


@pytest.mark.parametrize("describe", [False, True], ids=["before-first-call", "after-description"])
def test_initial_adaptive_view_is_counted_only_when_dispatched(lh, describe, request):
    c, conv, ids = lh.client(), uid(), seed(lh, 17)
    rows = {i: head(lh, i)["seq"] for i in ids}
    sent = []

    class Local:
        def infer(self, req, abort):
            if req.task == "hush":
                return Reply(LOCAL)
            if req.task == "decide":
                data = packet(req.prompt)["input"]
                assert "description" not in data and "changes.apply" in data["tools"]
                sent.append((req.task, {r["id"]: r["version"] for r in data["reminders"]}))
                return Reply(terminal("describe", name="changes.apply"))
            pytest.fail(f"unexpected task {req.task}")

    profile = inference.profile(None)
    # The initial snapshot fits only in the second case. Adding the real tool
    # description then exceeds that same cap with no further model dispatch.
    limit = 6500 if describe else 2000
    settings = profile.model_copy(update=dict(
        context_mode="adaptive", initial_chars=48000, auto_followup=False,
        context_limits={**profile.context_limits, "decide": limit}))
    lh.app._assistant = runtime.configured(Local(), "local-test", settings, url=None)
    mid, scope = uid(), dict(tools=["rename"], local_only=True)
    event = follow(c.send(conv, mid, "核对筛选结果", scope=scope))
    replay = follow(c.send(conv, mid, "核对筛选结果", scope=scope))
    record = audit(lh, conv)
    assert event["end"]["type"] == replay["end"]["type"] == "error"
    assert event["end"]["error"] == replay["end"]["error"] == record["result"]["code"] == "context_limit"
    assert "未执行" in event["end"]["detail"] and "未执行" in replay["end"]["detail"]
    assert not record["outcome"]["effects"] and not lh.cloud.bodies
    assert sent == ([("decide", rows)] if describe else [])
    blocked = record["found"][-1]
    assert blocked["task"] == "decide" and blocked["raw"] is None
    assert blocked["result"]["evidence"]["size"] > limit
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == len(ids)
    delivered = sent[0][1] if sent else {}
    sources = exposed(audit(lh, conv, kind=AUDIT_ASKED)["seen"])
    request.node.user_properties.append(("delivery", json.dumps(dict(
        dispatched=len(delivered), observed=len(record["observed"]), sources=len(sources)))))
    assert record["observed"] == sorted(delivered)
    assert sources == set(delivered.values())
