"""Independent, synthetic challenge. Every host service uses a fake loopback adapter."""
import pytest

import test_errand_authorization as simulation
from test_errand_authorization import browser, empty, host, inbox


@pytest.mark.parametrize("swap", [False, True])
def test_consent_belongs_to_the_same_visible_table_row(host, monkeypatch, swap):
    # Two rows use the same accessible control label, field name and value.
    # The row title is visible in the cell preceding each input.
    dom = simulation.DOM.replace("['Comments','textbox']", "['其他信息','textbox']")
    dom = dom.replace("const attrs = {name:k,", "const attrs = {name:['e1','e8'].includes(k) ? 'option[]' : k,")
    dom = dom.replace("closest:()=>null", """row:k==='e1'?'A#2':'A#1',
        closest(selector){return selector.startsWith('td') ? {previousElementSibling:{innerText:this.row}} : null}""")
    dom = dom.replace("['fill',ref,value]", "['fill',ref,value,el.row]")
    monkeypatch.setattr(simulation, "DOM", dom)
    h = host("Portside, if there's room.")
    args = dict(ref="e1", basis="said", source="Portside", value="Portside")
    decision, authorized = h.propose("fill", args)
    assert decision == "ask" and len(h.questions) == 1
    assert not h.calls[1:]
    out = h.dispatch("fill", authorized, change={"row": "A#1"} if swap else {})
    if swap:
        assert h.calls[1:] == [] and "error" in out
    else:
        assert h.calls[1:] == [["fill", "e1", "Portside", "A#2"]] and "Portside" in out["result"]
        assert "error" in h.dispatch("fill", authorized)
    h.revoke("Scratch that. Leave both blank.")
    # No action from the Agent. A page quote alone cannot reinstate it.
    count = len(h.calls)
    assert h.act("fill", {**args, "basis": "page", "ref": "e8"})["decision"] == "deny"
    assert len(h.questions) == 1 and len(h.calls) == count
