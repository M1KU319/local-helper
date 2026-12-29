"""Signed requests. Change device authority after rendering or just inside cloud dispatch."""
import json
import threading

import pytest
from decision_fixture import terminal
from privacy_decision import ORDINARY, PAUSE

from local_helper import gateway, runtime
from local_helper.secretary import FACT, ledger, wire
from local_helper.secretary.client import OuterError, follow
from test_agent_kernel import ZONE, lh, plan, uid
from test_authority import remember
from test_secretary import HUSH, revoke
from test_stage4_sources import audit


def signed(lh, c, text, scope, revoked):
    conv = uid()
    stream = c.send(conv, uid(), text, ZONE, scope=scope)
    if revoked:
        with pytest.raises(wire.Incomplete):
            follow(stream)
        with pytest.raises(OuterError) as denied:
            c.hello()
        assert denied.value.status == 401
    else:
        response = follow(stream)
        assert response["end"]["type"] == "done"
    lh.wait(lambda: not any(t.name == f"turn {conv}/1" for t in threading.enumerate()))
    with lh.env.pool.connection() as conn:
        turn = ledger.turn_head(conn, conv, 1)["payload"]
    return conv, turn


@pytest.mark.parametrize("revoked", [False, True], ids=["allowed", "revoked"])
def test_memory_privacy_inference_needs_current_authority(lh, monkeypatch, revoked, request):
    c, line = lh.client(), "合成标本存放在蓝柜第四层"
    lh.local.plan = plan(remember(line)).model_dump()
    lh.local.answers[HUSH] = lambda prompt: PAUSE if line in prompt else ORDINARY
    base = lh.app.assistant
    profile = base.policy.model_copy(update=dict(auto_followup=False))
    agent = lh.app._assistant = runtime.configured(base.agent.model, base.name, profile, health=base.health, url=base.url)
    render, ready = agent.renderer.prepare, []

    def prepare(task):
        dispatch = render(task)
        if task.name == "hush" and task.context["text"] == line:
            ready.append(True)
            if revoked:
                revoke(lh.env, c.device_id)
        return dispatch

    monkeypatch.setattr(agent.renderer, "prepare", prepare)
    conv, turn = signed(lh, c, "把刚才的标本位置记下来", dict(tools=["remember"], local_only=True), revoked)
    assert ready == [True] and not lh.cloud.bodies
    calls = sum(line in prompt for prompt in lh.local.asked(HUSH))
    count = lh.scalar("SELECT count(*) FROM records WHERE kind=%s", FACT)
    request.node.user_properties.append(("dispatch", json.dumps(dict(calls=calls, facts=count, status=turn["status"]))))
    if revoked:
        assert not count and not audit(lh, conv) and turn["status"] != "done"
        assert calls == 0
    else:
        assert calls == count == 1 and turn["status"] == "done"
        effect, = audit(lh, conv)["outcome"]["effects"]
        with lh.env.pool.connection() as conn:
            entry = ledger.head(conn, FACT, effect["id"])["payload"]
        assert entry["hush"] is True and entry["line"] == line


@pytest.mark.parametrize("revoked", [False, True], ids=["allowed", "revoked"])
def test_cloud_stream_needs_current_authority_after_preparation(lh, monkeypatch, revoked, request):
    c, text, answer = lh.client(), "本地码头几点关门?", "模拟码头十点关门"
    lh.local.prepare = dict(materials=[], question=text, entities=[])
    lh.cloud.answers.append([answer])
    base = lh.app.assistant
    lh.local.decision = lambda _: terminal()
    profile = base.policy.model_copy(update=dict(auto_followup=False))
    lh.app._assistant = runtime.configured(base.agent.model, base.name, profile, health=base.health, url=base.url)
    stream, ready = gateway.Gateway._stream, []

    def at_stream(self, rec, *args, **kwargs):
        assert rec["sensitive"]["action"] == "cloud" and not lh.cloud.calls
        ready.append(rec["outgoing"]["messages"])
        if revoked:
            revoke(lh.env, c.device_id)
        return stream(self, rec, *args, **kwargs)

    monkeypatch.setattr(gateway.Gateway, "_stream", at_stream)
    _, turn = signed(lh, c, text, dict(tools=[], local_only=False), revoked)
    messages, = ready
    assert text in messages[-1]["content"]
    request.node.user_properties.append(("dispatch", json.dumps(dict(
        calls=lh.cloud.calls, status=turn["status"], cloud_called=turn.get("cloud_called")))))
    if revoked:
        assert lh.cloud.calls == 0 and not lh.cloud.bodies
        assert turn["status"] != "done" and not turn.get("answer")
    else:
        assert lh.cloud.calls == 1 and lh.cloud.bodies[0]["messages"] == messages
        assert turn["status"] == "done" and turn["answered_by"] == "cloud" and turn["answer"] == answer


@pytest.mark.parametrize("withdraw", ["health", "money", None])
def test_only_current_topics_can_be_dispatched(lh, monkeypatch, withdraw):
    from test_secretary import SENSITIVE
    from test_secretary_consent import mine

    c, text, conv = lh.client(), "降压药还剩几天", uid()
    c.set_consent("health", True)
    lh.local.answers[SENSITIVE] = mine
    lh.local.prepare = dict(materials=[], question=text, entities=[])
    lh.cloud.answers.append(["模拟答复"])
    base = lh.app.assistant
    lh.local.decision = lambda _: terminal()
    profile = base.policy.model_copy(update=dict(auto_followup=False))
    lh.app._assistant = runtime.configured(base.agent.model, base.name, profile, health=base.health, url=base.url)
    stream, ready = gateway.Gateway._stream, []

    def at_stream(self, rec, *args, **kwargs):
        assert rec["sensitive"]["action"] == "cloud" and not lh.cloud.calls
        ready.append(rec["outgoing"]["messages"])
        if withdraw:
            c.set_consent(withdraw, False)
        return stream(self, rec, *args, **kwargs)

    monkeypatch.setattr(gateway.Gateway, "_stream", at_stream)
    response = follow(c.send(conv, uid(), text, ZONE, scope=dict(tools=[])))
    messages, = ready
    assert text in messages[-1]["content"]
    with lh.env.pool.connection() as conn:
        turn = ledger.turn_head(conn, conv, 1)["payload"]
    if withdraw == "health":
        assert not lh.cloud.calls and not lh.cloud.bodies
        assert not turn.get("cloud_called") and turn["status"] != "done"
        assert response["end"]["error"] == turn["error_code"] == "access_denied"
    else:
        assert lh.cloud.calls == 1 and lh.cloud.bodies[0]["messages"] == messages
        assert response["end"]["type"] == turn["status"] == "done"
