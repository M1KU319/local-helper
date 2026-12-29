"""Measure the actual action context and dispatch without a live model or personal data."""
import json
import os
from datetime import datetime
from pathlib import Path

from decision_fixture import apply, packet, terminal
from test_agent_kernel import ZONE, accepted, commit, create, head, lh, plan, uid

from local_helper.secretary import reminders as reminder_ops
from local_helper import runtime
from local_helper.contracts import Reply
from local_helper.secretary.client import follow
from local_helper.secretary import AUDIT_CORRECT, kernel, ledger


def test_default_snapshot_budget(lh, monkeypatch):
    """Keep the unpaged control with the original 48k cap. Default paging is tested separately."""
    client = lh.client()
    device = client.device_id
    lh.now = datetime.fromisoformat("2030-01-03T09:17:00+00:00")
    samples, ids = [], set()
    snapshots, calls, edits = [], [], []
    snapshot, change = kernel.snapshot, reminder_ops.change
    original = lh.app.assistant

    def measure(*args, **kwargs):
        result = snapshot(*args, **kwargs)
        snapshots.append(result.context)
        return result

    def dispatch(action, *args, **kwargs):
        edits.append(action.target)
        return change(action, *args, **kwargs)

    class Model:
        def infer(self, request, abort=None):
            if request.task != "decide":
                return original.agent.model.infer(request, abort)
            calls.append(request)
            context = packet(request.prompt)["input"]
            assert {k: context[k] for k in snapshots[-1]} == snapshots[-1]
            if context["steps"]:
                assert context["steps"][-1]["name"] == "changes.apply"
                assert context["steps"][-1]["code"] == "ok"
                assert len(snapshots) == 2
                assert any(row["id"] == target and row["text"] == "已核实末项"
                           for row in context["reminders"])
                return Reply(terminal("finish"))
            assert len(snapshots) == 1
            last = context["reminders"][-1]
            rename = dict(tool="rename", target=last["id"], version=last["version"], text="已核实末项")
            return Reply(apply(plan(rename).model_dump()))

    profile = original.policy.model_copy(update={"context_mode": "full", "auto_followup": False})
    lh.app._assistant = runtime.configured(Model(), original.name, profile, health=original.health, url=None)
    limit = profile.context_limits.get("decide", profile.context_chars)
    assert limit == 48_000
    for count in [1, 100, 200, 240, 260, 300, 400]:
        seed = plan(*(create(f"合成日程第{i:03d}项") for i in range(len(ids)+1, count+1)))
        created = commit(lh, accepted(lh, device), seed).evidence["effects"]
        ids.update(effect["id"] for effect in created)
        target = created[-1]["id"]
        before = head(lh, target)
        conv = uid()
        calls.clear()
        edits.clear()
        snapshots.clear()
        with monkeypatch.context() as patch:
            patch.setattr(kernel, "snapshot", measure)
            patch.setattr(reminder_ops, "change", dispatch)
            stream = client.send(conv, uid(), "将最新一条改名为已核实末项", ZONE,
                                 scope=dict(tools=["rename"], local_only=True))
            outcome = follow(stream)
        with lh.env.pool.connection() as conn:
            audit = ledger.head(conn, AUDIT_CORRECT, conv+"/1")["payload"]
        # A confirmed write refreshes the full context for the finish request.
        assert len(snapshots) == (2 if calls else 1)
        context = snapshots[0]
        assert len(ids) == len(context["reminders"]) == count
        assert {x["id"] for x in context["reminders"]} == ids
        event, = audit["found"]
        result, after = audit["result"], head(lh, target)
        if calls:
            assert len(calls) == 2 and outcome["end"]["type"] == "done", outcome["end"]
            assert all(len(item.prompt) <= limit for item in calls)
            size = len(calls[0].prompt)
            assert size <= limit and result["code"] == "ok"
            assert edits == [target] and event["raw"]["args"]["actions"][0]["target"] == target
            assert after["seq"] > before["seq"] and after["payload"]["text"] == "已核实末项"
            assert [x["id"] for x in result["evidence"]["effects"]] == [target]
            phase = "executed"
        else:
            assert not lh.cloud.bodies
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
