"""A0 production JS bridge. Compare direct requests and native POST controls, no remote I/O."""
import json

import pytest
import test_errand_authorization as simulated
from test_errand_authorization import CITY, URL, browser, empty, host, inbox  # noqa: F401


@pytest.mark.parametrize("destination", [
    URL + "/finish?mobile=13800138000",
    "https://form.example.test:8443/finish?mobile=13800138000",
    "https://例子.test/finish?mobile=13800138000",
])
def test_native_destination_is_not_a_disclosure_channel(host, monkeypatch, destination):
    endpoint = destination + "&proof=synthetic-secret"
    incoming = simulated.DOM.replace("action:url + '/finish'", "action:" + json.dumps(endpoint))
    assert incoming != simulated.DOM
    monkeypatch.setattr(simulated, "DOM", incoming)
    task = host("提交")
    assert task.act("fill", CITY)["decision"] == "allow"
    task.state = json.loads((task.d / "state.json").read_text())
    task.facts()
    assert task.propose("open", {"url": destination})[0] == "deny"
    assert task.propose("click", {"ref": "e4"})[0] == "deny"
    assert not task.questions
    assert task.calls == [["open", URL], ["fill", "e2", "青岛"]]
    for name in ("state.json", "gate.jsonl"):
        assert "synthetic-secret" not in (task.d / name).read_text()


def test_ordinary_post_query_still_gets_its_normal_confirmation(host, monkeypatch):
    endpoint = URL + "/finish?lang=zh&proof=synthetic-secret"
    incoming = simulated.DOM.replace("action:url + '/finish'", "action:" + json.dumps(endpoint))
    monkeypatch.setattr(simulated, "DOM", incoming)
    task = host("提交")
    assert task.act("fill", CITY)["decision"] == "allow"
    task.state = json.loads((task.d / "state.json").read_text())
    task.facts()
    assert task.act("click", {"ref":"e4"}, approve=True)["decision"] == "ask"
    assert len(task.questions) == 1
    assert task.calls[-2:] == [["click", "e4"], ["post", endpoint, "", "青岛"]]
    for name in ("state.json", "gate.jsonl"):
        assert "synthetic-secret" not in (task.d / name).read_text()
