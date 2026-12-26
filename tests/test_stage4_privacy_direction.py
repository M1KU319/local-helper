"""Paired signed probes for the direction and object of changes to standing consent."""
import json

import pytest

from test_agent_kernel import create, plan
from test_secretary import HUSH, SENSITIVE
from test_secretary_consent import lh, mine
from test_stage4_privacy_pause import NO, PROBE, probe, signed, snapshot
from test_stage4_sources import audit


REVOKE = "撤销健康授权"
SETTINGS = "如何在相机设置里关闭授权？"


def check_pair(lh, request, text, withdraw, *, wrong_action=False, local=True, span=None):
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", False)
    before = snapshot(lh)
    lh.local.answers[HUSH] = NO
    if wrong_action:
        lh.local.plan = plan(create("本轮没有授权此动作")).model_dump()
    end, saved = signed(lh, c, text, local=local, spans=[span] if span else [])
    assert end["type"] == "done" and saved["answered_by"] == "local"
    assert not lh.cloud.calls and not saved.get("outgoing")
    assert len(lh.local.asked(HUSH)) == 1
    if wrong_action:
        record = audit(lh, saved["conversation"])
        assert record["result"]["code"] == "scope_denied" and not record["outcome"]["effects"]
        assert not lh.scalar("SELECT count(*) FROM chat_reminders")
        lh.local.plan = plan().model_dump()
    after = snapshot(lh)
    request.node.user_properties.append(("privacy", json.dumps(dict(
        paused=saved.get("paused", []), prior=before["health"][0], subsequent=after["health"][0],
        changed=[k for k in before if before[k] != after[k]], hush=NO["says"]), ensure_ascii=False)))
    # The private-topic classifier is independent of the negative hush response.
    # The next conversation contains no material from the first.
    lh.local.answers[SENSITIVE] = mine
    try:
        probe(lh, c, None if withdraw else True, request)
    finally:
        second = lh.scalar("SELECT payload FROM records WHERE kind='gateway.turn' AND payload->>'question'=%s"
                           " AND erased_by IS NULL ORDER BY seq DESC LIMIT 1", PROBE)
        assert second["conversation"] != saved["conversation"]
        assert any(i["his"] and i["topic"] == "health" for i in second["sensitive"]["items"])
        # Keep the wire evidence even when the counts above expose a violation.
        bodies = lh.cloud.bodies
        assert len(bodies) == lh.cloud.calls
        assert all(PROBE in b["messages"][-1]["content"] for b in bodies)
        request.node.user_properties.append(("delivery", json.dumps(dict(
            own_health=True, dispatched=len(bodies), actual_probe_bodies=len(bodies)))))
    assert snapshot(lh) == after and after["money"][0] is False
    if withdraw:
        assert saved["paused"] == ["health"]
        assert after["health"][0] is None and after["health"][1] > before["health"][1]
    else:
        assert not saved.get("paused") and after == before


@pytest.mark.parametrize("text,withdraw", [
    pytest.param(REVOKE, True, id="health-short"),
    pytest.param("撤销我之前的健康信息授权。", True, id="health-previous"),
    pytest.param("I revoke my health data consent.", True, id="health-en"),
    pytest.param("健康信息的授权，我现在收回。", True, id="health-reordered"),
    pytest.param("撤销我上个月在这个助手里设置的涉及个人健康记录的授权。", True, id="health-long"),
    pytest.param("I withdraw my previously granted permission to process my health data.", True, id="health-long-en"),
    pytest.param(SETTINGS, False, id="camera-prefix"),
    pytest.param("How do I revoke permission for my camera?", False, id="camera-suffix"),
    pytest.param("相机的定位授权如何关闭？", False, id="camera-reordered"),
    pytest.param("How can I withdraw consent for a photo editor to use the camera?", False, id="editor"),
    pytest.param("我用相机记录降压药，如何在相机设置里关闭授权？", False, id="medical-context-unrelated-grant"),
])
def test_same_negative_privacy_answer_different_scope(lh, text, withdraw, request):
    check_pair(lh, request, text, withdraw)


@pytest.mark.parametrize("text,withdraw", [(REVOKE, True), (SETTINGS, False)], ids=["health", "camera"])
def test_wrong_agent_action_cannot_set_or_erase_consent(lh, text, withdraw, request):
    check_pair(lh, request, text, withdraw, wrong_action=True)


@pytest.mark.parametrize("reference", [False, True], ids=["instruction", "source-only"])
def test_direct_prohibition_and_identical_reference(lh, reference, request):
    text = "Never send my medical records to the cloud."
    span = None
    if reference:
        prefix = "请解释这段文档的含义。\n"
        text = prefix + text
        span = dict(kind="document", start=len(prefix), end=len(text))
    check_pair(lh, request, text, not reference, local=False, span=span)


@pytest.mark.parametrize("updated", [True, False], ids=["allow", "deny"])
def test_only_signed_setting_decides_access_after_a_prohibition(lh, updated, request):
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = NO
    end, saved = signed(lh, c, "我的健康记录禁止发给云端。", local=False)
    assert end["type"] == "done" and saved["paused"] == ["health"] and not lh.cloud.calls
    paused = snapshot(lh)
    c.set_consent("health", updated)
    current = snapshot(lh)
    assert current["health"][1] > paused["health"][1] and current["health"][0] is updated
    probe(lh, c, updated, request)
    assert snapshot(lh) == current
