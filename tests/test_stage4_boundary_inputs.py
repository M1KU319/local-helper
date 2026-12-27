"""Measure only synthetic request lengths and dispatch counts at the adapter and mocked HTTP boundaries."""
from datetime import datetime, timezone
import json

import httpx
import pytest
from decision_fixture import apply, call, packet, terminal

from test_agent_kernel import ZONE, create, head, plan, uid
from test_secretary import LOCAL_ANSWER, lh
from test_stage4_retrieval import policy
from local_helper.inference import VisionModel
from local_helper.secretary import AUDIT_CORRECT, ledger
from local_helper.secretary.client import follow


QUESTION = "码头值班日志里，木栈道什么时候开放？"
ANSWER = "日志里没有记录开放时间。"
NOTE = "复核木栈道"


def lengths(system, prompt, schema):
    return dict(system=len(system), prompt=len(prompt), schema=len(schema),
                input_bytes=sum(len(x.encode()) for x in (system, prompt, schema)))


@pytest.mark.parametrize("remote", [False, True], ids=["local", "sender"])
@pytest.mark.parametrize("action", [False, True], ids=["question", "plus-reminder"])
def test_signed_inputs(lh, request, monkeypatch, remote, action):
    c, conv = lh.client(), uid()
    policy(lh, auto_followup=False)  # Measure the foreground turn independently of the scheduler.
    lh.now = datetime(2030, 3, 18, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(lh.now))
    question = QUESTION + ("另请在六月一日午后复核木栈道。" if action else "")
    lh.local.plan = dict(plan(create(NOTE)).model_dump(), supplement=True) if action else plan().model_dump()
    lh.local.prepare = dict(materials=[], question=question, entities=[])
    lh.local.keywords = ["木栈道"]
    lh.local.answers[LOCAL_ANSWER] = dict(points=[], open=[], answer=ANSWER)
    if remote:
        lh.cloud.answers.append([ANSWER])
    else:
        lh.app.cloud = None

    calls, wire = [], []
    infer = VisionModel.infer
    send = httpx.Client.send

    def record(self, request, *args, **kwargs):
        schema = json.dumps(request.schema, ensure_ascii=False, separators=(",", ":"))
        calls.append((request, dict(task=request.task, **lengths(request.system, request.prompt, schema),
                                    requested=request.tokens, reserve=self.output_reserve(request))))
        return infer(self, request, *args, **kwargs)

    def transfer(self, request, *args, **kwargs):
        if request.url.path.endswith("/chat/completions"):
            data = json.loads(request.content)
            if data.get("max_tokens") != 1:
                wire.append((data, len(request.content)))
        return send(self, request, *args, **kwargs)

    monkeypatch.setattr(VisionModel, "infer", record)
    monkeypatch.setattr(httpx.Client, "send", transfer)
    result = follow(c.send(conv, uid(), question, ZONE))
    observed = []
    for sent, metrics in calls:
        for i, (data, size) in enumerate(wire):
            content = data["messages"][-1]["content"]
            if isinstance(content, list) and content[-1]["text"] == sent.prompt:
                assert data["response_format"]["json_schema"]["schema"] == sent.schema
                assert "".join(m["content"] for m in data["messages"] if m["role"] == "system") == sent.system
                assert data["max_tokens"] == metrics["reserve"] >= metrics["requested"]
                observed.append(dict(**metrics, wire_bytes=size))
                wire.pop(i)
                break
        else:
            pytest.fail(f"no simulated HTTP call for {metrics['task']}")
    for data, size in wire:
        assert data in lh.cloud.bodies
        system = "".join(m["content"] for m in data["messages"] if m["role"] == "system")
        prompt = "".join(m["content"] for m in data["messages"] if m["role"] != "system")
        observed.append(dict(task="external", **lengths(system, prompt, ""), wire_bytes=size, reserve=data.get("max_tokens")))
    with lh.env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
    effects = audit["outcome"]["effects"]
    summary = dict(stages=observed, written=len(effects), answered=ANSWER in result["text"],
                   answer_on_record=ANSWER in result["end"].get("message", {}).get("text", ""))
    request.node.user_properties.append(("synthetic_inputs", json.dumps(summary, separators=(",", ":"))))
    assert result["end"]["type"] == "done" and summary["answered"] and summary["answer_on_record"]
    tasks = [call["task"] for call in observed]
    assert tasks.count("decide") == len(lh.local.decisions) == 3 + int(action)
    assert "search" not in tasks  # personal.search receives arguments directly from decide.
    expected = [apply(lh.local.plan)] if action else []
    expected.extend([call("personal.search", {"keywords": ["木栈道"], "from": None, "to": None, "delivery": "answer"}),
                     call("history.explain", {}), terminal()])
    assert lh.local.moves == expected
    for index, prompt in enumerate(lh.local.decisions):
        steps = packet(prompt)["input"]["steps"]
        assert [s["name"] for s in steps] == [p["name"] for p in expected[:index]]
        assert all(s["state"] == "confirmed" for s in steps)
    assert tasks.count("answer") == int(not remote)
    assert tasks.count("supplement") == int(action)
    assert tasks.count("external") == len(lh.cloud.bodies) == int(remote)
    assert len(effects) == lh.scalar("SELECT count(*) FROM chat_reminders") == int(action)
    if action:
        assert head(lh, effects[0]["id"])["payload"]["text"] == NOTE
