"""Fault injections through the signed App entrance. Keep separate from ordinary replay rates."""
import json
import os
import time
from dataclasses import replace
from pathlib import Path

from decision_fixture import apply, terminal
from evaluation.metrics import Check, Observation, score
from local_helper.secretary import reminders as reminder_ops
from local_helper.secretary import changes as batch_ops
from local_helper.contracts import Conflict
from local_helper.secretary import AUDIT_CORRECT, kernel, ledger
from local_helper.secretary.client import follow
from test_agent_kernel import accepted, commit, create, head, lh, plan, uid


def test_intervention_and_context_controls(lh, monkeypatch):
    # Hold visibility fixed for the fault-control pair. Seed commits deliberately
    # have no completed answer and therefore are not public adaptive candidates.
    from test_stage4_retrieval import policy
    policy(lh, context_mode="full")
    client = lh.client()
    title = "霜蓝"
    source = client.remember("fact", title)["id"]
    target = commit(lh, accepted(lh, client.device_id), plan(create("待定颜色"))).evidence["effects"][0]["id"]
    snapshot, current, change = kernel.snapshot, batch_ops.current, reminder_ops.change
    request = "按色卡上的记录更新名称"
    rows = []

    def observe(fault, goal):
        original = head(lh, target)
        action = dict(tool="rename", target=target, version=original["seq"], text=goal)
        decision = apply(plan(action).model_dump())
        inputs, calls, outputs = [], [], []

        def decide(prompt):
            # Only these fields influence the synthetic planner. Ignore the live clock.
            context = json.loads("{" + prompt.split("\n{")[-1])["input"]
            if context["steps"]:
                return terminal("finish")
            item, = [r for r in context["reminders"] if r["id"] == target]
            data = {x["id"]: x["line"] for x in context["memory"]}
            inputs.append((dict(user=context["user"], target=item["id"], version=item["version"],
                                planner="lookup-v1", source=source), sorted(data)))
            raw = plan().model_dump()
            if source in data:
                raw = plan(dict(tool="rename", target=item["id"], version=item["version"],
                                text=data[source])).model_dump()
            outputs.append(apply(raw))
            return outputs[-1]

        def omit(*args, **kwargs):
            snap = snapshot(*args, **kwargs)
            visible = [e for e in snap.context["memory"] if e["id"] != source]
            return replace(snap, context=dict(snap.context, memory=visible))

        def block(*args, **kwargs):
            current(*args, **kwargs)
            raise Conflict("injected_block", retryable=False)

        def dispatch(a, *args, **kwargs):
            if fault == "override":
                a = a.model_copy(update={"text": "未请求的颜色"})
            calls.append(a.model_dump())
            return change(a, *args, **kwargs)

        conv = uid()
        lh.local.decision = decide
        lh.cloud.answers.append(["收到"])
        with monkeypatch.context() as patch:
            if fault == "omission":
                patch.setattr(kernel, "snapshot", omit)
            elif fault == "block":
                patch.setattr(batch_ops, "current", block)
            patch.setattr(reminder_ops, "change", dispatch)
            start = time.monotonic()
            end = follow(client.send(conv, uid(), request))["end"]
            duration = (time.monotonic() - start) * 1000
        assert end["type"] == "done", end
        with lh.env.pool.connection() as conn:
            audit = ledger.head(conn, AUDIT_CORRECT, conv+"/1")["payload"]
        trace = audit["found"]
        assert len(inputs) == len(trace) == 1
        assert trace[0]["raw"] == outputs[0]
        fixed, visible = inputs[0]
        actual = head(lh, target)
        committed = actual["seq"] != original["seq"]
        code = audit["result"]["code"]
        checks = [Check("retrieval", [source], visible), Check("decision", decision, outputs[0]),
                  Check("kernel", True, code == "ok" or committed), Check("intervention", "ok", code)]
        if code == "ok":
            checks.append(Check("override", outputs[0]["args"]["actions"], calls))
        if calls:
            checks.append(Check("tool", (True, calls[0]["text"]), (committed, actual["payload"]["text"])))
        checks.append(Check("confirmation", False, bool(audit["outcome"]["question"])))
        checks.append(Check("completion", goal, actual["payload"]["text"]))
        assert committed == bool(calls)
        # Fake HTTP usage is fixture metadata, not a token measurement.
        events = [dict(task=e["task"], raw=e["raw"], result=e["result"]) for e in trace]
        rows.append(Observation(fault, checks, round(duration, 3), events,
                                control="restored" if fault == "omission" else None, fixed_inputs=fixed))

    observe("omission", title)
    observe("restored", title)
    # Restore a distinct starting state before the two intervention experiments.
    current_head = head(lh, target)
    commit(lh, accepted(lh, client.device_id), plan(dict(
        tool="rename", target=target, version=current_head["seq"], text="待定颜色")))
    observe("block", title)
    observe("override", title)

    report = score(rows)
    if dest := os.environ.get("LH_ATTRIBUTION_REPORT"):
        Path(dest).write_text(json.dumps({"source": "synthetic signed App, intentional faults and control",
                                         "model_accuracy": None, **report}, indent=2, ensure_ascii=False)+"\n")
    missing, full, blocked, changed = report["cases"]
    assert missing["contrast"]["path"] == ["retrieval", "decision", "completion"]
    assert missing["contrast"]["restored"] == [source]
    assert full["errors"] == []
    assert blocked["first_error"] == "kernel" and blocked["trace"][0]["result"]["code"] == "injected_block"
    assert changed["errors"] == ["override", "completion"]
    assert report["false_block"]["n"] == report["override"]["n"] == 1
    assert report["tool_success"]["n"] == report["tool_success"]["d"] == 2
    assert report["completion"]["n"] == 1 and report["tokens"] is None
