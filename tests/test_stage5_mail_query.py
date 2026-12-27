"""Offline reproductions of the ambiguous fourth-stage mail reads."""
import json

import jsonschema
import pytest
from pydantic import ValidationError

from test_agent_kernel import accepted, lh, uid
from test_stage4_mail import NOW, SOURCE, mail, setup
from test_stage4_retrieval import policy
from test_stage4_sources import audit, send
from local_helper import runtime
from local_helper.contracts import Choice, Conflict
from local_helper.secretary import consent, kernel


def choice(**read):
    return dict(actions=[], question=None, read=read)


@pytest.mark.parametrize("read", [
    dict(resource="mail_threads"), dict(resource="mail_threads", source=SOURCE),
    dict(resource="mail_threads", device="collector"), dict(resource="mail_threads", source="", device="collector"),
    dict(resource="mail_threads", source=SOURCE, device=None),
    dict(resource="mail_sources", source=SOURCE), dict(resource="mail_sources", device="collector"),
    dict(resource="mail_sources", source=None, device=None), dict(resource="mail_sources", limit=0),
    dict(resource="mail_sources", limit=True), dict(resource="mail_threads", device="collector", source=SOURCE, limit=101),
])
def test_invalid_mail_queries_rejected_by_both_contracts(read):
    form = runtime.tool_form(Choice, ["remember"])
    validator = jsonschema.Draft202012Validator(form)
    request = choice(**read)
    assert not validator.is_valid(request)
    with pytest.raises(ValidationError):
        Choice.model_validate(request)


def two(lh, monkeypatch):
    client, spec = setup(lh, monkeypatch)
    other = "mail:second@example.org"
    mail(lh, "second", NOW, source=other)
    grants = (*lh.app.s.mail_watch_grants, (other, spec["device"], client.device_id))
    monkeypatch.setitem(vars(lh.app.s), "mail_watch_grants", grants)
    return client, sorted((dict(source=source, device=device) for source, device, _ in grants),
                          key=lambda item: item["source"])


def test_signed_mail_page_has_real_limits_and_header_only(lh, monkeypatch):
    c, allowed = two(lh, monkeypatch)
    policy(lh, context_mode="catalog", auto_followup=False)
    pages = []
    def choose(prompt):
        data = json.loads(prompt.splitlines()[-1])["input"]
        assert "支付一笔款" not in prompt
        if "page" not in data:
            return choice(resource="mail_sources", limit=1)
        page = data["page"]
        pages.append(page)
        if len(pages) == 1:
            return choice(resource="mail_sources", limit=1, cursor=page["next"])
        if len(pages) == 2:
            return choice(resource="mail_threads", **page["items"][0])
        return dict(actions=[], question="请选择邮件。")

    lh.local.plan = choose
    conv = uid()
    send(c, conv, uid(), "只列邮件头", dict(tools=[], local_only=True))
    assert [p["items"] for p in pages[:2]] == [[item] for item in allowed]
    assert pages[0]["next"] and pages[1]["next"] is None
    assert len(pages) == 3 and pages[2]["resource"] == "mail_threads" and len(pages[2]["items"]) == 1
    assert [a["result"]["code"] for a in audit(lh, conv)["found"][:3]] == ["read"] * 3
    assert not lh.cloud.bodies


def test_sources_cursor_must_be_delivered_and_current(lh, monkeypatch):
    c, allowed = two(lh, monkeypatch)
    turn, snap = accepted(lh, c.device_id)
    def page(resource="mail_sources", **params):
        request = Choice.model_validate(choice(resource=resource, limit=1, **params))
        return kernel.query(lh.app, turn, snap, request.read)

    first, observe = page()
    assert first["items"] == allowed[:1] and first["next"]
    assert not snap.mail_reads and consent.UNCLEAR not in snap.sources
    with pytest.raises(Conflict, match="invalid_cursor"):
        page(cursor=first["next"])
    observe()
    assert consent.UNCLEAR in snap.sources
    assert set(snap.mail_reads) == {(allowed[0]["source"], allowed[0]["device"])}
    with pytest.raises(Conflict, match="invalid_cursor"):
        page(resource="mail_threads", cursor=first["next"], **allowed[0])
    # The unobserved source has been withdrawn. Restart, do not silently skip it.
    grant = (allowed[0]["source"], allowed[0]["device"], c.device_id)
    monkeypatch.setitem(vars(lh.app.s), "mail_watch_grants", (grant,))
    with pytest.raises(Conflict, match="stale_cursor"):
        page(cursor=first["next"])
