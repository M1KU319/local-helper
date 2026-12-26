"""A retry can carry a private input from the first request even without a page."""
import pytest

from test_agent_kernel import lh
from test_secretary import INFERRED, revoke
from test_stage4_followup_budget import audit, run
from test_stage4_followup_habits import habits, line, use
from test_stage4_retrieval import policy, small

from local_helper.contracts import Conflict
from local_helper.secretary import REMINDER


@pytest.mark.parametrize("withdraw", [False, True], ids=["authorized", "revoked"])
def test_initial_followup_material_is_reauthorized_on_retry(lh, monkeypatch, request, withdraw):
    c = lh.client()
    habits(lh, c, 1)
    turn, _ = small(lh, c.device_id)
    policy(lh, context_mode="adaptive", retries=2)
    renderer = lh.app.assistant.renderer
    render = renderer.prepare
    prepared = []

    def prepare(task):
        dispatch = render(task)
        if task.name == "infer":
            assert "page" not in task.context and task.context["habits"][0]["line"] == line(1)
            prepared.append(bool(task.feedback))
            if task.feedback:
                assert task.feedback[0]["result"]["code"] == "invalid_habit_reference"
                if withdraw:
                    revoke(lh.env, c.device_id)
        return dispatch

    monkeypatch.setattr(renderer, "prepare", prepare)
    responses = iter([use("h99"), use("h1")])
    lh.local.answers[INFERRED] = lambda _: next(responses)
    if withdraw:
        with pytest.raises(Conflict, match="revoked"):
            run(lh, turn)
        assert not audit(lh, turn)
    else:
        run(lh, turn)
        record = audit(lh, turn)
        assert record["observed"] == ["h1"] and len(record["effects"]) == 1
    prompts = lh.local.asked(INFERRED)
    request.node.user_properties.append(("retry_dispatch", dict(prepared=len(prepared), sent=len(prompts))))
    assert prepared == [False, True]
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == int(not withdraw)
    assert len(prompts) == (1 if withdraw else 2)
    assert all(line(1) in p for p in prompts)
