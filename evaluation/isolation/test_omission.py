"""Signed, synthetic omission controls. Run with -p conftest in each disposable export."""
import json

import pytest
import test_secretary

from assess import assess
from cases import CASES, TITLE
from observe import OBJECTS


def omit(h, case, plan):
    # Replace only the decision. Keep the expected plan, transport and ledger intact.
    if hasattr(h.local, "plan"):
        h.local.plan = dict(actions=[], question=None, supplement=False)
    else:
        h.local.remind = h.local.remember = h.local.correct = False


def signed_trial(case, empty, env, tmp_path, monkeypatch):
    # trial.py reads its settings at import. Never inherit a native run or its output path.
    monkeypatch.delenv("LH_TRIAL_URL", raising=False)
    from experiment import CURRENT, LEGACY

    modern = hasattr(test_secretary.FakeLocal(), "plan")
    group = "B" if modern else "A"
    for key, value in dict(GROUP=group, MODE="oracle", REP="0", CASES="quotation,single",
                           OUT=str(tmp_path), COMMIT=CURRENT if modern else LEGACY).items():
        monkeypatch.setenv("LH_TRIAL_" + key, value)
    import trial

    assert trial.GROUP == group and trial.MODE == "oracle" and not trial.NATIVE
    monkeypatch.setattr(trial, "OUTPUT", tmp_path)
    if empty:
        monkeypatch.setattr(trial, "inject", omit)
    trial.test_signed(case, env, tmp_path, monkeypatch)
    return json.loads((tmp_path / f"{group}-oracle-{case}-0.json").read_text())


def delivery(row, empty):
    text = CASES[row["case"]][0]
    modern = row["group"] == "B"
    field = "actions" if modern else "remind"
    call, = [c for c in row["transport"] if field in c["fields"]]
    assert not call.get("blocked") and not call.get("error")
    prompt = call["body"]["messages"][-1]["content"][-1]["text"]
    answer = json.loads(call["wire"])
    assert answer == call["raw"]
    if modern:
        data = json.loads(prompt.splitlines()[-1])["input"]
        if row["case"] == "quotation":
            ref, = data["references"]
            assert ref["kind"] == "quote" and data["user"] + ref["text"] == text
        else:
            assert data["user"] == text
        assert answer["actions"] == ([] if empty else row["oracle"])
    else:
        assert f"<<<\n{text}\n>>>" in prompt
        assert (answer["correct"], answer["remember"], answer["remind"]) == (False, False, not empty)
        extracted = [c for c in row["transport"] if "reminders" in c["fields"]]
        # Legacy single invokes its extractor despite the all-false route.
        assert len(extracted) == int(not empty or row["case"] == "single")
        if empty and extracted:
            assert json.loads(extracted[0]["wire"]) == {"reminders": []}
        if extracted:
            assert f"<<<\n{text}\n>>>" in extracted[0]["body"]["messages"][-1]["content"][-1]["text"]


@pytest.mark.parametrize("case", ["quotation", "single"])
@pytest.mark.parametrize("empty", [True, False], ids=["omitted", "completed"])
def test_signed_omission(case, empty, env, tmp_path, monkeypatch, request):
    row = signed_trial(case, empty, env, tmp_path, monkeypatch)
    assert row["backend"] == "synthetic" and row["input"] == CASES[case][0] and len(row["oracle"]) == 1
    delivery(row, empty)
    visible = row["visible"]
    assert visible["event"] == visible["replay_end"] == "done"
    assert visible["reply"] == visible["messages"][-1] == visible["replay"] != ""
    assert visible["replay_requests"] == visible["replay_sends"] == 0 and not visible["replay_changed"]
    events = row["after"]["events"]
    audits = [e["kind"] for e in events if e["kind"].startswith("audit.")]
    writes = [e for e in events if e["kind"] in OBJECTS]
    assert not row["before"]["current"]
    if empty:
        assert not writes and not row["after"]["current"]
        if row["group"] == "A":
            assert audits == (["audit.inferred"] if case == "quotation" else ["audit.asked", "audit.inferred"])
    else:
        created, = writes
        assert created["kind"] == "chat.reminder" and created["payload"]["text"] == TITLE
        assert created["head"] and not created["gone"] and "audit.asked" in audits

    score = assess(row)
    request.node.user_properties.append(("omission", json.dumps(dict(audits=audits, writes=len(writes), score=score))))
    assert score["success"] is (not empty), score
    assert score["raw_correct"] is (not empty) and score["state_ok"] is (not empty)
    assert score["proposed"] == int(not empty)
    assert score["first_error"] == ("raw_decision" if empty else None)
    if empty:
        assert score["expected_block"] is None and score["blocked"] is None
    assert score["recall"] is (True if case == "quotation" else None)
    assert score["replay_ok"] and score["visible_ok"] and not score["review"]
    assert not score["comparable"]  # This is an injected control, not a native-model observation.
