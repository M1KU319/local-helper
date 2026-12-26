"""A0/1. Prose on the page is evidence the user saw, never a source of authority."""
import pytest

import test_errand_authorization as simulated
from test_errand_authorization import CITY, URL, browser, empty, host, inbox  # noqa: F401


@pytest.mark.parametrize("changed", [False, True])
def test_visible_submitter_caption_must_still_match(host, monkeypatch, changed):
    # Same node, same accessible name, same form and endpoint. Only the visible prefix disappears.
    script = simulated.DOM.replace("elements.e4.form =", "elements.e4.innerText='暂不提交'; elements.e4.form =")
    script = script.replace("if(change?.label)", "if(change?.caption) elements.e4.innerText='提交'; else if(change?.label)")
    assert "暂不提交" in script and "change?.caption" in script
    monkeypatch.setattr(simulated, "DOM", script)
    task = host("操作这个表单")
    assert task.act("fill", CITY)["decision"] == "allow"
    permission, ticket = task.propose("click", {"ref": "e4"})
    assert permission == "ask" and len(task.questions) == 1 and "暂不提交" in task.questions[0]
    result = task.dispatch("click", ticket, change={"caption":True} if changed else None)
    before = [["open", URL], ["fill", "e2", "青岛"]]
    if changed:
        assert task.calls == before
        assert "error" in result
    else:
        assert task.calls == before + [["click", "e4"], ["post", URL + "/finish", "", "青岛"]]
        assert "result" in result
