"""Change a signed approval after the sending checkpoint and before the simulated network call."""
import pytest

from local_helper import gateway
from local_helper.secretary import LEARN, SERVER, consent, ledger
from test_secretary import revoke, uid
from test_secretary_consent import card, chat, click, head, lh, proactive
from test_secretary_erase_late import forget, keep


@pytest.mark.parametrize("how", ["once", "always"])
@pytest.mark.parametrize("cut", [None, "money", "health", "device", "erase", "new_card"])
def test_resend_authority_at_actual_dispatch(lh, env, monkeypatch, how, cut, request):
    owner, other, conv = lh.client(), lh.client(), uid()
    habit = keep(lh)
    question = "我的降压药还剩几天"
    local = chat(lh, owner, conv, question)["text"]
    assert local and head(env, conv, 1)["answered_by"] == "local"
    lid = card(lh)["learn_id"]
    stream, prepared = gateway.Gateway._stream, []

    def intervene(self, rec, *args, **kwargs):
        sending = head(env, conv, 1)
        assert sending["resent"]["state"] == "sending" and lh.cloud.calls == 0
        assert sending["outgoing"]["topics"] == ["health"]
        assert question in sending["outgoing"]["messages"][-1]["content"]
        prepared.append((self, sending["resent"]))
        if cut in ("health", "money"):
            other.set_consent(cut, False)
        elif cut == "erase":
            forget(lh, habit)
        elif cut == "device":
            revoke(env, owner.device_id)
        elif cut == "new_card":
            # A later ledger entry can carry exactly the same values, but not the same click sequence.
            with env.pool.connection() as conn:
                row, = consent.questions(conn, lid)
                p = {**row["payload"], "status": "asked", "answered": None}
                ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(LEARN, lid, p, ledger.now_ms())], 1 << 20)
        return stream(self, rec, *args, **kwargs)

    monkeypatch.setattr(gateway.Gateway, "_stream", intervene)
    lh.cloud.answers.append(["合成答复"])
    click(lh, owner, lid, how)
    lh.wait(lambda: not lh.app.resending)
    (gw, permit), = prepared
    p = head(env, conv, 1)
    sent = cut in (None, "money")
    request.node.user_properties.append(("delivery", (lh.cloud.calls, p["answered_by"], p["resent"]["state"])))
    assert lh.cloud.calls == len(lh.cloud.bodies) == int(sent)
    assert p["cloud_called"] is sent and ("outgoing" in p) == sent
    display = other.turn(conv, 1)
    assert display["turn"]["cloud_called"] is sent
    if sent:
        assert p["resent"]["state"] == "done" and p["answered_by"] == "cloud"
        assert (p["answer"], p["local_answer"]) == ("合成答复", local)
        assert lh.cloud.bodies[0]["messages"] == p["outgoing"]["messages"]
        click(lh, owner, lid, how)
    else:
        assert (p["answered_by"], p["answer"]) == ("local", local)
        assert p["resent"]["state"] == ("gone" if cut == "erase" else "withdrawn")
        if cut == "health":
            assert p["resent"]["back"] == ["health"]
            assert "没有发" in proactive(env, "cloud")[-1]["text"]
            assert card(lh)["status"] == "asked"
    # A delayed host retry carrying the previous sequence is never a fresh user click.
    gw.resend(conv, 1, {k: permit[k] for k in ("seq", "topics", "by", "learn_id")})
    assert len(prepared) == 1 and lh.cloud.calls == int(sent)
    assert head(env, conv, 1) == p
