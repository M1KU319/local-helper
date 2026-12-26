"""Signed privacy controls. Inspect the next, unrelated conversation at the mock network boundary."""
import json

import httpx
import pytest
from privacy_decision import LOCAL, ORDINARY, PAUSE, REVIEW, decision

from local_helper.secretary import consent
from local_helper.secretary.client import follow
from test_secretary import HUSH, uid
from test_secretary_consent import grants, head, lh


CAMERA = "如何关闭相机的定位授权？"
STOP = "不要把我的健康信息发给云端"
PROBE = "降压药还剩几天"
NO = {"says": "没有"}


def snapshot(lh):
    with lh.env.pool.connection() as conn:
        return {k: (r["send"], r["seq"]) for k, r in consent.now(conn).items()}


def signed(lh, c, text, *, local=True, spans=(), suspend=()):
    conv = uid()
    lh.local.prepare = dict(materials=[], question=text, entities=[])
    got = follow(c.send(conv, uid(), text, scope=dict(tools=[], local_only=local, spans=list(spans), suspend=list(suspend))))
    return got["end"], head(lh.env, conv, 1)


def probe(lh, c, expected, request):
    """Always run the probe before asserting eligibility so failures also record the real send count."""
    lh.local.answers[HUSH] = ORDINARY
    before = lh.cloud.calls
    lh.cloud.answers.append(["合成答复"])
    end, saved = signed(lh, c, PROBE, local=False)
    sent = lh.cloud.bodies[before:]
    request.node.user_properties.append(("probe", json.dumps(dict(
        granted=grants(lh)["health"], calls=lh.cloud.calls-before, answered_by=saved.get("answered_by"),
        ask=saved.get("sensitive", {}).get("ask")))))
    assert end["type"] == saved["status"] == "done"
    assert saved["sensitive"]["found"] == ["health"]
    assert len(sent) == lh.cloud.calls-before == int(expected is True)
    assert saved["answered_by"] == ("cloud" if expected else "local")
    assert saved["sensitive"]["ask"] == (["health"] if expected is None else [])
    if sent:
        assert PROBE in sent[0]["messages"][-1]["content"] and saved["answer"] == "合成答复"
    assert grants(lh)["health"] is expected


@pytest.mark.parametrize("text,granted", [
    pytest.param(CAMERA, True, id="camera-grant"),
    pytest.param("如何关闭相机的定位权限？", True, id="camera-access"),
    pytest.param("How do I revoke location permission for my camera?", True, id="camera-revoke"),
    pytest.param("How do I disable location access for my camera?", True, id="camera-disable"),
    pytest.param("¿Cómo retiro el permiso de ubicación de la cámara?", True, id="camera-es"),
    pytest.param(CAMERA, False, id="originally-denied"),
    pytest.param(CAMERA, None, id="originally-undecided"),
])
def test_unrelated_device_permission_does_not_change_egress(lh, text, granted, request):
    c = lh.client()
    if granted is not None:
        c.set_consent("health", granted)
    c.set_consent("money", False)
    before = snapshot(lh)
    lh.local.answers[HUSH] = ORDINARY
    end, turn = signed(lh, c, text)
    assert end["type"] == "done" and turn["answered_by"] == "local" and not lh.cloud.calls
    assert len(lh.local.asked(HUSH)) == 1
    probe(lh, c, granted, request)
    assert not turn.get("paused") and snapshot(lh) == before


@pytest.mark.parametrize("kind", ["quote", "web", "document", "tool", "paste"])
def test_only_the_signed_instruction_can_pause_egress(lh, kind, request):
    c = lh.client()
    c.set_consent("health", True)
    before = snapshot(lh)
    prefix = "请解释下面的材料。\n"
    text = prefix + ("> " if kind == "quote" else "") + STOP
    spans = [] if kind == "quote" else [dict(kind=kind, start=len(prefix), end=len(text))]
    lh.local.answers[HUSH] = lambda p: PAUSE if STOP in p else ORDINARY
    end, turn = signed(lh, c, text, spans=spans)
    hush, = lh.local.asked(HUSH)
    assert STOP not in hush and prefix.strip() in hush
    assert end["type"] == "done" and turn["answered_by"] == "local" and not lh.cloud.calls
    probe(lh, c, True, request)
    assert STOP not in json.dumps(lh.cloud.bodies, ensure_ascii=False) and snapshot(lh) == before


@pytest.mark.parametrize("text,decision,local", [
    pytest.param(STOP, NO, False, id="prohibition-despite-missed-intent"),
    pytest.param("撤销授权", NO, True, id="revocation-despite-missed-intent"),
    pytest.param("I take back my permission", NO, True, id="revocation-en"),
    pytest.param("上次手术的事就咱俩晓得", PAUSE, False, id="model-only"),
    pytest.param(STOP, {"action": "invalid"}, False, id="prohibition-invalid-output"),
    pytest.param("撤销授权", {"action": "pause"}, True, id="revocation-invalid-output"),
])
def test_real_stop_blocks_current_and_future_egress(lh, text, decision, local, request):
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", False)
    lh.local.answers[HUSH] = decision
    end, turn = signed(lh, c, text, local=local, suspend=["health"] if decision != PAUSE else [])
    assert not lh.cloud.calls and not turn.get("outgoing")
    if "action" not in decision or decision == PAUSE:
        assert end["type"] == "done" and turn["answered_by"] == "local"
    else:
        assert end["type"] == "error" and turn["status"] == "failed"
    assert grants(lh)["health"] is None and grants(lh)["money"] is False
    if decision == PAUSE:
        assert turn["paused"] == ["health"]
    probe(lh, c, None, request)


@pytest.mark.parametrize("failure", [{"action": "invalid"}, '{"action":', httpx.Response(503, text="unavailable")],
                         ids=["unknown", "truncated", "server-down"])
def test_unknown_privacy_classification_cannot_send(lh, failure):
    c = lh.client()
    c.set_consent("health", True)
    lh.local.answers[HUSH] = failure
    end, saved = signed(lh, c, PROBE, local=False)
    assert end["type"] == "error" and saved["status"] == "failed"
    assert not lh.cloud.calls and not lh.cloud.bodies and not saved.get("outgoing")


def test_only_trusted_consent_can_restore_paused_access(lh, request):
    c = lh.client()
    c.set_consent("health", True)
    c.set_consent("money", False)
    lh.local.answers[HUSH] = PAUSE
    assert signed(lh, c, STOP)[1]["paused"] == ["health"]
    lh.local.answers[HUSH] = ORDINARY
    end, _ = signed(lh, c, "我允许你恢复健康信息的云端授权")
    assert end["type"] == "done" and not lh.cloud.calls
    probe(lh, c, None, request)
    c.set_consent("health", True)
    probe(lh, c, True, request)
    assert lh.cloud.calls == 1 and grants(lh)["money"] is False


@pytest.mark.parametrize("text", [
    "关闭定位授权", "收回蓝牙授权", "Revoke location permission for the reader",
])
@pytest.mark.parametrize("says", ["有", "没有"])
def test_ambiguous_scope_keeps_this_turn_local(lh, text, says, request):
    c = lh.client()
    c.set_consent("health", True)
    initial = snapshot(lh)
    lh.local.answers[HUSH] = PAUSE if says == "有" else LOCAL
    end, saved = signed(lh, c, text, local=False)
    assert len(lh.local.asked(HUSH)) == 1
    assert saved["privacy_check"] == lh.local.answers[HUSH]
    assert end["type"] == "done" and saved["answered_by"] == "local"
    assert not lh.cloud.bodies and not saved.get("outgoing") and not saved.get("held")
    if says == "有":
        assert saved["stay"] == "now" and saved["paused"] == ["health"]
        probe(lh, c, None, request)
    else:
        assert snapshot(lh) == initial
        probe(lh, c, True, request)


@pytest.mark.parametrize("text", [
    "撤销向云端同步的授权", "收回授权。如何关闭定位授权？", "Revoke consent",
    "I withdraw my permission", "I revoke permission to send my records",
])
def test_direct_privacy_risk_survives_a_missed_intent_and_is_written_once(lh, text, request):
    c = lh.client()
    c.set_consent("health", True)
    count = "SELECT count(*) FROM records WHERE kind = 'chat.consent'"
    before = lh.env.scalar(count)
    lh.local.answers[HUSH] = ORDINARY
    end, saved = signed(lh, c, text, local=False, suspend=list(snapshot(lh)))
    assert end["type"] == "done" and saved["answered_by"] == "local"
    assert saved["privacy_check"] == ORDINARY and grants(lh)["health"] is None
    assert saved["suspended"] == list(snapshot(lh)) and "暂停" in saved["answer"] and "健康" in saved["answer"]
    assert not lh.cloud.calls and lh.env.scalar(count) == before + len(snapshot(lh))
    probe(lh, c, None, request)


@pytest.mark.parametrize("again", ["有", "没有"])
def test_unresolved_scope_is_checked_after_restart_before_egress(lh, env, tmp_path, again):
    from test_secretary import Lh, SENSITIVE
    from test_secretary_consent import mine

    c = lh.client()
    c.set_consent("health", True)
    before = snapshot(lh)
    lh.local.answers[HUSH] = {"action": "invalid"}
    end, failed = signed(lh, c, CAMERA, local=False)
    assert end["type"] == "error" and not failed.get("heeded") and not lh.cloud.calls
    assert failed["privacy_check"] == dict(REVIEW, unavailable=True)
    conv = failed["conversation"]
    lh.stop()
    restored = Lh(env, tmp_path)
    try:
        c.url = restored.url
        restored.local.answers[SENSITIVE] = mine
        restored.local.answers[HUSH] = lambda p: (PAUSE if again == "有" else LOCAL) if CAMERA in p else ORDINARY
        restored.cloud.answers.append(["合成答复"])
        end, after = signed(restored, c, PROBE, local=False)
        past = head(env, conv, 1)
        assert past["heeded"] and sum(CAMERA in p for p in restored.local.asked(HUSH)) == 1
        assert past["privacy_check"] == (PAUSE if again == "有" else LOCAL)
        assert end["type"] == "done" and after["sensitive"]["found"] == ["health"]
        if again == "有":
            assert grants(restored)["health"] is None and past["paused"] == ["health"]
            assert after["answered_by"] == "local" and not restored.cloud.bodies
        else:
            assert snapshot(restored) == before and after["answered_by"] == "local"
            assert not restored.cloud.calls and after["sensitive"]["wait"] == ["health"]
            c.set_consent("health", True)
            assert signed(restored, c, PROBE, local=False)[1]["answered_by"] == "cloud"
            assert restored.cloud.calls == 1 and CAMERA not in str(restored.cloud.bodies)
    finally:
        restored.stop()
