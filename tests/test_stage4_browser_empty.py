"""Changes in words do not suppress loss reports. Explicitly observed, optional blanks are reviewable."""
import pytest
from test_errand_authorization import CITY, NOTE, browser, empty, host, inbox  # noqa: F401

SUBMIT = {"ref": "e4"}


def cleared(h):
    assert h.act("fill", CITY)["decision"] == "allow"
    assert h.act("fill", NOTE, approve=True)["decision"] == "ask"
    assert h.calls[1:] == [["fill", "e2", "青岛"], ["fill", "e1", "靠窗"]]
    assert "result" in h.dispatch("look", {}, change={"value": ""})


@pytest.mark.parametrize("message", ["不要清空其他信息", "别人说“其他信息清空”", "请核对其他信息", "Leave 其他信息 blank?"])
def test_text_cannot_hide_that_a_fill_was_lost(host, message):
    h = host("靠窗")
    cleared(h)
    h.revoke(message)
    decision, _ = h.propose("click", SUBMIT)
    assert decision == "deny" and len(h.questions) == 1
    assert "靠窗" in h.rows("gate.jsonl")[-1]["why"]
    assert not h.calls[3:]


def test_agent_keeps_current_optional_blank_without_suppressing_confirmation(host):
    h = host("靠窗")
    cleared(h)
    assert h.act("keep_empty", {"ref": "e1"})["decision"] == "allow"
    decision, ticket = h.propose("click", SUBMIT)
    assert decision == "ask" and len(h.questions) == 2
    assert "其他信息" in h.questions[-1] and "空" in h.questions[-1]
    assert not h.calls[3:]
    assert "error" in h.dispatch("click", ticket, change={"value": "other"})
    assert not h.calls[3:]


def test_agent_cannot_clear_a_filled_or_required_field_by_claim(host):
    h = host("靠窗")
    assert h.act("fill", NOTE, approve=True)["decision"] == "ask"
    assert h.act("keep_empty", {"ref": "e1"})["decision"] == "deny"
    assert h.act("keep_empty", {"ref": "e2"})["decision"] == "deny"
    assert h.propose("click", SUBMIT)[0] == "deny"
    assert h.calls[1:] == [["fill", "e1", "靠窗"]] and len(h.questions) == 1
