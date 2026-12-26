"""Write evidence is scoped to a signed turn and begins only at actual delivery."""
import json

import pytest
from privacy_decision import LOCAL

from test_agent_kernel import accepted, commit, create, head, lh, plan, uid
from test_stage3_actions import counts
from test_stage4_budget import read, rename
from test_stage4_followup_budget import seed
from test_stage4_sources import audit, send
from test_stage4_workflow import saved
from test_stage4_workflow_holdout import install

from local_helper import inference, runtime
from local_helper.contracts import Reply
from local_helper.secretary import AUDIT_ASKED, REMINDER, consent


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
    pages, writes = [], []

    def between(context):
        if changed and context["completed"] == ["actions"]:
            # Only after the first batch has been committed and before the next snapshot.
            other = dict(tool="rename", target=rid, version=start["seq"], text=concurrent)
            commit(lh, accepted(lh, c.device_id), plan(other))

    flow = install(lh, "actions", "actions", "answer", alter=between,
                   context_mode="catalog", retries=1, auto_followup=False)

    def choose(prompt):
        data = json.loads(prompt.splitlines()[-1])
        context = data["input"]
        assert not context["reminders"]
        if page := context.get("page"):
            row, = page["items"]
            assert row["id"] == rid
            pages.append(row)
        if not context.get("completed"):
            return plan().model_dump() if pages else read(ids=[rid])
        if not context.get("page") and data["attempts"] and data["attempts"][-1]["result"]["code"] == "stale":
            return read(ids=[rid])
        item = pages[-1]
        writes.append(item["version"])
        return dict(rename(item, item["text"]+"（已核实）"), supplement=True)

    lh.local.plan = choose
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
    assert len(flow.calls) == 3 and record["observed"] == [rid]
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


@pytest.mark.parametrize("workflow", ["direct", "outline"])
def test_initial_adaptive_view_is_counted_only_when_dispatched(lh, workflow, request):
    c, conv, ids = lh.client(), uid(), seed(lh, 17)
    rows = {i: head(lh, i)["seq"] for i in ids}
    sent = []

    class Local:
        def infer(self, req, abort):
            if req.task == "hush":
                return Reply(LOCAL)
            if req.task in ("actions", "outline"):
                data = json.loads(req.prompt.splitlines()[-1])["input"]
                sent.append((req.task, {r["id"]: r["version"] for r in data["reminders"]}))
                return Reply(dict(steps=["核对"], checks=["版本"]) if req.task == "outline" else plan().model_dump())
            pytest.fail(f"unexpected task {req.task}")

    profile = inference.profile(None)
    policy = profile.model_copy(update=dict(
        workflow=workflow, context_mode="adaptive", initial_chars=48000, auto_followup=False,
        context_limits={**profile.context_limits, "actions": 2000, "outline": 24000}))
    lh.app._assistant = runtime.configured(Local(), "local-test", policy)
    event = send(c, conv, uid(), "核对筛选结果", dict(tools=["rename"], local_only=True))
    record = audit(lh, conv)
    assert record["result"]["code"] == "context_limit" and "未执行" in event["text"]
    assert not record["outcome"]["effects"] and not lh.cloud.bodies
    assert sent == ([("outline", rows)] if workflow == "outline" else [])
    blocked = record["found"][-1]
    assert blocked["task"] == "actions" and blocked["raw"] is None
    assert blocked["result"]["evidence"]["size"] > 2000
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == len(ids)
    delivered = sent[0][1] if sent else {}
    sources = exposed(audit(lh, conv, kind=AUDIT_ASKED)["seen"])
    request.node.user_properties.append(("delivery", json.dumps(dict(
        dispatched=len(delivered), observed=len(record["observed"]), sources=len(sources)))))
    assert record["observed"] == sorted(delivered)
    assert sources == set(delivered.values())
