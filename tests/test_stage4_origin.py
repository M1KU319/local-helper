"""Provenance in the change explanation is independent of prompt IDs."""
import pytest

from local_helper.secretary import decisions


@pytest.mark.parametrize("origin", ["asked", "heard", "inferred"])
def test_time_explanation_uses_the_event_origin(origin):
    reminder = dict(tz="UTC", due_ms=2_000_000_000_000, created_ms=1_900_000_000_000,
                    origin=origin, text="样本", conversation_id="conv", turn=1, reminder_id="r",
                    repeat=None, model="alternate", prompt="unrelated")
    p = decisions._time(reminder, {"kind":"chat.message", "id":"r"})["payload"]
    assert p["detail"]["origin"] == origin
    explanations = {decisions.change(dict(p, prompt=x)) for x in (None, "memo-88", "actions-7", "同意")}
    assert len(explanations) == 1 and ("哪天几点问" in explanations.pop()) == (origin == "inferred")
    assert decisions.change(dict(p, detail={})) == "告诉我哪天几点，就改这一条"
