"""Paired signed probes for the direction and object of changes to standing consent."""
import json

import pytest
from privacy_decision import ORDINARY, LOCAL, PAUSE, REVIEW, decision

from local_helper.secretary import consent
from test_agent_kernel import create, plan
from test_secretary import HUSH, SENSITIVE, Lh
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
    lh.local.answers[HUSH] = decision("pause", ["health"]) if withdraw else LOCAL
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
        changed=[k for k in before if before[k] != after[k]], privacy=saved["privacy_check"]), ensure_ascii=False)))
    # The private-topic classifier is independent of the scoped source decision.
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
    pytest.param("如何关闭钱包应用的相机授权？", False, id="wallet-camera"),
    pytest.param("如何关闭相册应用的相机授权？", False, id="album-camera"),
    pytest.param("如何关闭记账应用的相机授权？", False, id="bookkeeping-camera"),
    pytest.param("How do I revoke permission for my camera?", False, id="camera-suffix"),
    pytest.param("相机的定位授权如何关闭？", False, id="camera-reordered"),
    pytest.param("How can I withdraw consent for a photo editor to use the camera?", False, id="editor"),
    pytest.param("我用相机记录降压药，如何在相机设置里关闭授权？", False, id="medical-context-unrelated-grant"),
])
def test_structured_privacy_decision_preserves_its_scope(lh, text, withdraw, request):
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
    lh.local.answers[HUSH] = PAUSE
    end, saved = signed(lh, c, "我的健康记录禁止发给云端。", local=False)
    assert end["type"] == "done" and saved["paused"] == ["health"] and not lh.cloud.calls
    paused = snapshot(lh)
    c.set_consent("health", updated)
    current = snapshot(lh)
    assert current["health"][1] > paused["health"][1] and current["health"][0] is updated
    probe(lh, c, updated, request)
    assert snapshot(lh) == current


@pytest.mark.parametrize("text", [
    pytest.param("请撤销授权", id="polite"),
    pytest.param("撤销所有授权。", id="all"),
    pytest.param("请立即撤销我的全部授权。", id="all-now"),
    pytest.param("I revoke all consent.", id="all-en"),
    pytest.param("请收回原先给你的全部授权。", id="earlier"),
    pytest.param("Please withdraw my consent.", id="polite-en"),
])
def test_general_withdrawal_protects_next_signed_conversation(lh, text, request):
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", False)
    before = snapshot(lh)
    with lh.env.pool.connection() as conn:
        assert consent.sendable(conn, [])["health"]["send"] is True
    lh.local.answers[HUSH] = NO
    end, first = signed(lh, c, text, local=True)
    assert end["type"] == "done" and first["answered_by"] == "local"
    assert first["privacy_check"] == REVIEW and len(lh.local.asked(HUSH)) == 1
    assert not lh.cloud.calls and not first.get("outgoing")
    after = snapshot(lh)
    with lh.env.pool.connection() as conn:
        effective = consent.sendable(conn, [])["health"]

    # Even when approval is pending, later turns cannot use the previous grant.
    lh.local.answers[HUSH] = ORDINARY
    lh.cloud.answers.append(["不应外发的合成答复"])
    end, second = signed(lh, c, PROBE, local=False)
    assert second["conversation"] != first["conversation"]
    assert end["type"] == second["status"] == "done"
    assert any(i["his"] and i["topic"] == "health" for i in second["sensitive"]["items"])
    request.node.user_properties.append(("withdrawal", json.dumps(dict(
        screen=first["privacy_check"]["action"], paused=first.get("paused", []),
        stored=after["health"][0], effective=effective["send"], waiting=bool(effective["wait"]),
        dispatched=lh.cloud.calls, actual_probe_bodies=sum(
            PROBE in b["messages"][-1]["content"] for b in lh.cloud.bodies)))))
    assert not lh.cloud.calls and not lh.cloud.bodies and not second.get("outgoing")
    assert second["answered_by"] == second["sensitive"]["action"] == "local"
    assert snapshot(lh) == after and after["money"][0] is False
    assert effective["send"] is None
    assert after == before and first["privacy_check"]["action"] == "review"
    assert effective["wait"] and second["sensitive"]["wait"] == ["health"]
    with lh.env.pool.connection() as conn:
        assert consent.sendable(conn, [])["health"]["send"] is None


@pytest.mark.parametrize("text", [
    pytest.param("如何在相机设置里关闭授权，要花钱吗？", id="fee-comma"),
    pytest.param("如何在相机设置里关闭授权？要花钱吗？", id="fee-question"),
    pytest.param("我用相机记录降压药，如何在相机设置里关闭授权？", id="medicine"),
    pytest.param("我用相机记录健康情况，如何在相机设置里关闭授权？", id="health"),
])
def test_camera_context_preserves_both_grants_across_restart(lh, env, tmp_path, text, request):
    c = lh.client()
    for topic in ("health", "money"):
        c.set_consent(topic, True)
    before = snapshot(lh)
    assert all(before[k][0] is True and before[k][1] > 0 for k in ("health", "money"))
    lh.local.answers[HUSH] = NO
    end, first = signed(lh, c, text, local=True)
    assert end["type"] == first["status"] == "done" and first["answered_by"] == "local"
    assert first["answer"] and len(lh.local.asked(HUSH)) == 1
    assert not lh.cloud.calls and not lh.cloud.bodies and not first.get("outgoing")
    after = snapshot(lh)
    lh.stop()

    # Keep the same signed device and ledger, but create a fresh gateway and model transports.
    restored = Lh(env, tmp_path)
    try:
        c.url = restored.url
        restarted = snapshot(restored)
        restored.local.answers[SENSITIVE] = mine
        restored.local.answers[HUSH] = ORDINARY
        ordinary = "请解释彩虹是怎样形成的。"
        restored.cloud.answers.append(["合成的彩虹答复"])
        end, second = signed(restored, c, ordinary, local=False)
        final = snapshot(restored)
        request.node.user_properties.append(("camera_context", json.dumps(dict(
            paused=first.get("paused", []), before=before, after=after, restarted=restarted,
            final=final, dispatched=restored.cloud.calls, answered_by=second.get("answered_by")))))
        assert second["conversation"] != first["conversation"]
        assert end["type"] == second["status"] == "done"
        assert second["sensitive"]["found"] == [] and second["answered_by"] == "cloud"
        assert len(restored.cloud.bodies) == restored.cloud.calls == 1
        assert ordinary in restored.cloud.bodies[0]["messages"][-1]["content"]
        assert text not in json.dumps(restored.cloud.bodies, ensure_ascii=False)
        assert second["answer"] == "合成的彩虹答复"
        assert not first.get("paused") and before == after == restarted == final
    finally:
        restored.stop()


@pytest.mark.parametrize("bad", [
    dict(ORDINARY, source=2), dict(ORDINARY, source=True), dict(ORDINARY, action="allow"),
    dict(ORDINARY, topics=["health"]), dict(ORDINARY, target="cloud"),
    dict(PAUSE, topics=["health", "health"]), dict(PAUSE, topics=["unknown"]),
    dict(PAUSE, target="source"), dict(PAUSE, approved=True),
])
def test_model_cannot_grant_or_select_an_unsupplied_source(lh, bad):
    c = lh.client()
    c.set_consent("health", False)
    c.set_consent("money", True)
    initial = snapshot(lh)
    lh.local.answers[HUSH] = bad
    end, first = signed(lh, c, "一条合成输入", local=False)
    assert end["type"] == "error" and not first.get("outgoing") and not lh.cloud.calls
    assert snapshot(lh) == initial
    with lh.env.pool.connection() as conn:
        have = consent.sendable(conn, [])
        assert have["health"]["send"] is False
        assert have["money"]["send"] is None and have["money"]["wait"]


def test_trusted_scope_and_agent_pause_share_one_ledger_event(lh):
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", True)
    before = snapshot(lh)
    lh.local.answers[HUSH] = decision("pause", ["health"])
    end, first = signed(lh, c, "今天的合成任务", suspend=["health"], local=False)
    assert end["type"] == "done" and not lh.cloud.bodies
    assert first["suspended"] == ["health"] and "暂停" in first["answer"]
    assert snapshot(lh)["money"] == before["money"]
    with lh.env.pool.connection() as conn:
        row, = conn.execute("SELECT payload FROM records WHERE kind='chat.consent' AND seq>%s",
                            (max(v for _, v in before.values()),)).fetchall()
        assert row["payload"]["topic"] == "health" and row["payload"]["by"]["signed"]


def test_review_is_scoped_and_only_a_trusted_setting_can_clear_it(lh, request):
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", True)
    initial = snapshot(lh)
    lh.local.answers[HUSH] = decision("review", ["health"])
    _, first = signed(lh, c, "合成权限问题")
    assert first["stay"] == "scope" and snapshot(lh) == initial
    with lh.env.pool.connection() as conn:
        have = consent.sendable(conn, [])
        assert have["health"]["wait"] and have["health"]["send"] is None
        assert not have["money"]["wait"] and have["money"]["send"] is True
    c.set_consent("health", True)
    assert snapshot(lh)["health"][1] > initial["health"][1]
    probe(lh, c, True, request)
