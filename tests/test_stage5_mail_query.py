"""Offline reproductions of the ambiguous fourth-stage mail reads."""
import jsonschema
import pytest
from decision_fixture import call, packet, terminal
from pydantic import ValidationError

from test_agent_kernel import accepted, lh, uid
from test_stage4_mail import NOW, SOURCE, mail, setup
from test_stage4_retrieval import policy
from test_stage4_sources import audit, send
from local_helper.contracts import CatalogRead, Conflict
from local_helper.secretary import consent, kernel


@pytest.mark.parametrize("read", [
    dict(resource="mail_threads"), dict(resource="mail_threads", source=SOURCE),
    dict(resource="mail_threads", device="collector"), dict(resource="mail_threads", source="", device="collector"),
    dict(resource="mail_threads", source=SOURCE, device=None),
    dict(resource="mail_sources", source=SOURCE), dict(resource="mail_sources", device="collector"),
    dict(resource="mail_sources", source=None, device=None), dict(resource="mail_sources", limit=0),
    dict(resource="mail_sources", limit=True), dict(resource="mail_threads", device="collector", source=SOURCE, limit=101),
])
def test_invalid_mail_queries_rejected_by_both_contracts(lh, monkeypatch, read):
    client, _ = setup(lh, monkeypatch)
    policy(lh, context_mode="catalog", auto_followup=False, retries=0)
    attempts = iter([terminal("describe", name="catalog.read"), call("catalog.read", read), terminal("finish")])
    lh.local.decision = lambda _: next(attempts)
    monkeypatch.setattr(kernel, "query", lambda *a, **kw: pytest.fail("malformed query reached storage"))
    conv = uid()
    send(client, conv, uid(), "查看合成邮件列表", dict(tools=[], local_only=True))
    assert lh.local.moves[:2] == [terminal("describe", name="catalog.read"), call("catalog.read", read)]
    form = packet(lh.local.decisions[1])["input"]["description"]["input"]
    validator = jsonschema.Draft202012Validator(form)
    assert not validator.is_valid(read)
    with pytest.raises(ValidationError):
        CatalogRead.model_validate({"read": read})
    result = audit(lh, conv)
    assert result["result"]["code"] == "invalid_schema"
    assert not result["observed"] and not result["outcome"]["effects"] and not lh.cloud.bodies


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
        data = packet(prompt)["input"]
        assert "支付一笔款" not in prompt
        if not data["steps"] and "description" not in data:
            return terminal("describe", name="catalog.read")
        if "page" not in data:
            return call("catalog.read", dict(resource="mail_sources", limit=1))
        page = data["page"]
        pages.append(page)
        if len(pages) == 1:
            return call("catalog.read", dict(resource="mail_sources", limit=1, cursor=page["next"]))
        if len(pages) == 2:
            return call("catalog.read", dict(resource="mail_threads", **page["items"][0]))
        return terminal("question", text="请选择邮件。")

    lh.local.decision = choose
    conv = uid()
    result = send(c, conv, uid(), "只列邮件头", dict(tools=[], local_only=True))
    assert "请选择邮件。" in result["text"]
    assert [m["action"] for m in lh.local.moves] == ["describe", "call", "call", "call", "question"]
    validator = jsonschema.Draft202012Validator(packet(lh.local.decisions[1])["input"]["description"]["input"])
    for move in lh.local.moves[1:4]:
        validator.validate(move["args"])
    assert [p["items"] for p in pages[:2]] == [[item] for item in allowed]
    assert pages[0]["next"] and pages[1]["next"] is None
    assert len(pages) == 3 and pages[2]["resource"] == "mail_threads" and len(pages[2]["items"]) == 1
    assert [a["result"]["code"] for a in audit(lh, conv)["found"] if a["raw"]["action"] == "call"] == ["read"] * 3
    assert not lh.cloud.bodies


def test_sources_cursor_must_be_delivered_and_current(lh, monkeypatch):
    c, allowed = two(lh, monkeypatch)
    turn, snap = accepted(lh, c.device_id)
    def page(resource="mail_sources", **params):
        request = CatalogRead.model_validate(dict(read=dict(resource=resource, limit=1, **params)))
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
