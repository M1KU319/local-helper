"""Measure the actual action context and dispatch without a live model or personal data."""
import json
import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from test_agent_kernel import ZONE, accepted, commit, create, head, lh, plan, uid

from local_helper.secretary import reminders as reminder_ops
from local_helper import runtime
from local_helper.contracts import Reply
from local_helper.secretary import AUDIT_CORRECT, kernel, ledger


def test_default_snapshot_budget(lh, monkeypatch):
    """Keep the unpaged control with the original 48k cap. Default paging is tested separately."""
    device = lh.client().device_id
    lh.now = datetime.fromisoformat("2030-01-03T09:17:00+00:00")
    samples, ids = [], set()
    snapshots, calls, edits = [], [], []
    snapshot, change = kernel.snapshot, reminder_ops.change

    def measure(*args, **kwargs):
        result = snapshot(*args, **kwargs)
        snapshots.append(result.context)
        return result

    def dispatch(action, *args, **kwargs):
        edits.append(action.target)
        return change(action, *args, **kwargs)

    class Model:
        def infer(self, request, abort=None):
            calls.append(request)
            context = json.loads(request.prompt.splitlines()[-1])["input"]
            assert request.task == "actions" and snapshots == [context]
            last = context["reminders"][-1]
            return Reply(plan(dict(tool="rename", target=last["id"], version=last["version"],
                                   text="已核实末项")).model_dump())

    assistant = runtime.configured(Model(), None)
    assistant = replace(assistant, policy=assistant.policy.model_copy(update={"context_mode": "full"}))
    profile = assistant.policy
    limit = profile.context_limits.get("actions", profile.context_chars)
    assert limit == 48_000
    for count in [1, 100, 200, 240, 260, 300, 400]:
        seed = plan(*(create(f"合成日程第{i:03d}项") for i in range(len(ids)+1, count+1)))
        created = commit(lh, accepted(lh, device), seed).evidence["effects"]
        ids.update(effect["id"] for effect in created)
        target = created[-1]["id"]
        before = head(lh, target)
        run = lh.app._accept(device, uid(), uid(), "将最新一条改名为已核实末项", ZONE, None)
        calls.clear()
        edits.clear()
        snapshots.clear()
        with monkeypatch.context() as patch:
            patch.setattr(kernel, "snapshot", measure)
            patch.setattr(reminder_ops, "change", dispatch)
            lh.app.actions(run, assistant)
        with lh.env.pool.connection() as conn:
            audit = ledger.head(conn, AUDIT_CORRECT, run.conversation+"/1")["payload"]
        context, = snapshots
        assert len(ids) == len(context["reminders"]) == count
        assert {x["id"] for x in context["reminders"]} == ids
        event, = audit["found"]
        result, after = audit["result"], head(lh, target)
        if calls:
            model_call, = calls
            size = len(model_call.prompt)
            assert size <= limit and result["code"] == "ok"
            assert edits == [target] and event["raw"]["actions"][0]["target"] == target
            assert after["seq"] > before["seq"] and after["payload"]["text"] == "已核实末项"
            assert [x["id"] for x in result["evidence"]["effects"]] == [target]
            phase = "executed"
        else:
            assert result["code"] == "context_limit" and not result["retryable"]
            size = result["evidence"]["size"]
            assert size > limit == result["evidence"]["limit"]
            assert event["raw"] is None and not event["usage"] and not edits
            assert not audit["outcome"]["effects"] and before["seq"] == after["seq"]
            phase = "pre_inference_context_limit"
        samples.append(dict(reminders=count, snapshot_chars=len(json.dumps(context, ensure_ascii=False)),
                            prompt_chars=size, limit_chars=limit, model_calls=len(calls), tool_calls=len(edits),
                            result=result["code"], phase=phase, model_accuracy=None, tokens=None))
    assert all(r["phase"] == "executed" for r in samples if r["reminders"] in (1, 200))
    assert len(samples) == 7
    if destination := os.environ.get("LH_SNAPSHOT_REPORT"):
        Path(destination).write_text(json.dumps(samples, indent=2) + "\n", encoding="utf-8")
