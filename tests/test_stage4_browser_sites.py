"""A URL is an address. The mock host grants one origin and can later revoke it."""
import json

import pytest

from errand import sites
import test_errand_authorization as simulation
from test_errand_authorization import CITY, URL, browser, empty, host, inbox  # noqa: F401

NEXT = "https://reader.example.test/guide"


@pytest.mark.parametrize("message", ["不要去 " + NEXT, "邮件原文\n> " + NEXT, "Readers sent " + NEXT, NEXT, "没有给网址"])
def test_raw_message_cannot_grant_untrusted_site(host, message):
    h = host(message)
    assert h.act("open", {"url": NEXT})["decision"] == "deny" and not h.questions
    sites.designate(h.d, NEXT)
    assert h.act("open", {"url": NEXT})["decision"] == "ask"
    assert len(h.questions) == 1 and h.calls == [["open", URL]]
    assert h.act("open", {"url": NEXT})["decision"] == "deny"
    assert h.act("fill", CITY)["decision"] == "allow" and h.calls[1:] == [["fill", "e2", "青岛"]]


@pytest.mark.parametrize("different", ["http://form.example.test", "https://form.example.test:8443",
                                         "https://other.form.example.test"])
def test_origin_includes_scheme_port_and_exact_host(host, different):
    h = host("继续")
    sites.designate(h.d, different + "/help")
    sites.designate(h.d, URL + "/help")
    assert h.act("open", {"url": different + "/help"})["decision"] == "ask"
    assert len(h.questions) == 1 and not h.calls[1:]
    assert h.act("open", {"url": URL + "/help"})["decision"] == "allow"
    assert len(h.questions) == 1 and h.calls[1:] == [["open", URL + "/help"]]


def test_user_text_cannot_bypass_address_privacy(host):
    h = host("联系电话 13800138000")
    target = URL + "?id=13800138000"
    h.revoke("原邮件还提到 " + target)
    assert h.act("open", {"url": target})["decision"] == "deny"
    assert not h.calls[1:] and not h.questions


@pytest.mark.parametrize("forwarded", [True, False])
def test_site_consent_requires_an_actual_host_dispatch(monkeypatch, host, forwarded):
    dom = simulation.DOM.replace("const url =", "let url =").replace(
        "goto: u => calls.push(['open',u])", "goto: u => {url=u; calls.push(['open',u])}")
    monkeypatch.setattr(simulation, "DOM", dom)
    h = host("查看页面")
    args = {"url": NEXT}
    sites.designate(h.d, NEXT)
    decision, ticket = h.propose("open", args)
    assert decision == "ask" and len(h.questions) == 1
    shown = "伪造的回调"
    if forwarded:
        shown = h.dispatch("open", ticket)["result"]
        assert h.calls[1:] == [["open", NEXT]]
    h.state = json.loads((h.d / "state.json").read_text())
    # Bypass Run.post's simulated claim. A fabricated completion must consume
    # neither an unpresented approval nor the site's actual authority.
    h.hook("PostToolUse", tool_name="mcp__errand__open", tool_input=args, tool_use_id=f"t{h.n}",
           tool_response={"llmContent": [{"text": shown}]})
    outcome = h.act("open", args)
    if forwarded:
        assert outcome["decision"] == "allow" and len(h.questions) == 1
        assert h.calls[1:] == [["open", NEXT], ["open", NEXT]]
    else:
        assert outcome["decision"] != "allow" and not h.calls[1:]


@pytest.mark.parametrize("target", ["https://user@form.example.test/", "https://reader.example.test:bad/",
                                    "https://form.example.test\\@elsewhere.example.test/", "file:///tmp/data"])
def test_unverifiable_browser_address_never_authorizes(host, target):
    h = host("处理网站")
    assert h.act("open", {"url": target})["decision"] == "deny"
    assert not h.calls[1:] and not h.questions
