"""Only the live, unchanged browser can supply the full query for the current snapshot."""
import json

import pytest
import test_errand_authorization as simulation
from test_errand_authorization import CITY, URL, browser, empty, host, inbox  # noqa: F401


@pytest.mark.parametrize("corrupt", ["route", "digest", "settings", "permission", "missing", "new_query"])
def test_untrusted_or_changed_destination_does_not_dispatch(host, monkeypatch, corrupt):
    endpoint = URL + "/finish?proof=synthetic-secret"
    dom = simulation.DOM.replace("action:url + '/finish'", "action:" + json.dumps(endpoint))
    dom = dom.replace("if(change?.label)", "if(change?.action) elements.e4.form.action=change.action; else if(change?.label)")
    monkeypatch.setattr(simulation, "DOM", dom)
    h = host("提交")
    assert h.act("fill", CITY)["decision"] == "allow"
    if corrupt == "new_query":
        permission, ticket = h.propose("click", {"ref": "e4"})
        assert permission == "ask" and len(h.questions) == 1
        assert "error" in h.dispatch("click", ticket, change={"action": endpoint + "&other=1"})
    else:
        h.state = json.loads((h.d / "state.json").read_text())
        plan = h.state["items"]["e4"]["plan"]
        if corrupt == "permission":
            from errand import sites
            path = sites.channel(plan["address"]["route"])
            path.chmod(0o666)
        elif corrupt == "missing":
            del plan["address"]
        elif corrupt == "settings":
            plan["settings"] = "0" * 64
        else:
            plan["address"][corrupt] = "0" * len(plan["address"][corrupt])
        decision, why = h.pre("click", {"ref": "e4"})
        assert decision == "deny" and "核验" in why and "_dispatch" not in h.updated
        assert not h.questions
    assert h.calls == [["open", URL], ["fill", "e2", "青岛"]]
    for file in ("state.json", "gate.jsonl", "ledger.jsonl"):
        assert "synthetic-secret" not in (h.d / file).read_text()
