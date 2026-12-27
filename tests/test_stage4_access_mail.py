"""Signed requests and synthetic RFC822 headers. No live mail, inference or delivery."""
from copy import deepcopy
import json
import threading

import pytest

from decision_fixture import apply, call, terminal
from test_agent_kernel import ZONE, lh, uid
from test_authority import remember
from test_secretary import revoke
from test_stage4_mail import REQUEST, SOURCE, THREAD, setup
from test_stage4_retrieval import policy
from test_stage4_sources import audit

from local_helper.secretary.turn import Turn
from local_helper.secretary import HABIT, consent, kernel, wire
from local_helper.secretary.client import OuterError, follow


@pytest.mark.parametrize("cut", ["mail_sources", "mail_threads", "feedback"])
@pytest.mark.parametrize("withdraw", ["grant", "collector", "owner", None], ids=["grant", "collector", "owner", "authorized"])
def test_signed_mail_page_requires_live_grants_at_dispatch(lh, monkeypatch, request, cut, withdraw):
    c, spec = setup(lh, monkeypatch)
    conv, mid = uid(), uid()
    scope = dict(tools=["remember"], local_only=True)
    policy(lh, context_mode="catalog", retries=3, auto_followup=False)
    rendered, dispatched, received, snapshots, traces = [], [], [], {}, []
    renderer = lh.app.assistant.renderer
    prepare, query, run = renderer.prepare, kernel.query, Turn.execute

    def stage(page, feedback, steps):
        if steps and steps[-1]["name"] == "changes.apply" and steps[-1]["code"] == "ok":
            return "finish"
        if page:
            return page["resource"]
        if feedback and feedback[-1]["result"]["code"] == "invalid_schema":
            if cut == "mail_threads":
                assert feedback[-1]["raw"] == call("catalog.read", {"resource": "mail_sources"}, text="合成歧义")
                return "initial"
            assert feedback[-1]["raw"]["echo"] == "合成的同名邮件"
            return "feedback"
        return "initial"

    def capture(app, turn, snapshot, selection):
        page, observe = query(app, turn, snapshot, selection)
        snapshots[selection.resource] = snapshot
        return page, observe

    def record(self):
        try:
            return run(self)
        finally:
            traces.append(deepcopy(self.trace))

    def at_boundary(task):
        send = prepare(task)
        if task.name != "decide":
            return send
        page = task.context.get("page")
        step = stage(page, task.feedback, task.context["steps"])
        rendered.append(step)
        if step == cut and rendered.count(step) == 1:
            if page:
                assert len(page["items"]) == 1
            if withdraw == "grant":
                monkeypatch.setitem(vars(lh.app.s), "mail_watch_grants", ())
            if withdraw == "collector":
                revoke(lh.env, spec["device"])
            if withdraw == "owner":
                revoke(lh.env, c.device_id)

        def dispatch(abort):
            dispatched.append(step)
            return send(abort)
        return dispatch

    def decide(prompt):
        data = json.loads(prompt.splitlines()[-1])
        view = data["input"]
        page = view.get("page")
        received.append(stage(page, data["attempts"], view["steps"]))
        assert view["permissions"]["local_only"] and not view["reminders"] and not view["memory"]
        assert "支付一笔款" not in prompt
        if received[-1] == "finish":
            return terminal("finish")
        if cut == "mail_threads" and len(received) == 1:
            # Exercise the recovery path before a successful read. A later
            # revocation must terminate this path even with retries left.
            return call("catalog.read", {"resource": "mail_sources"}, text="合成歧义")
        if received[-1] == "feedback":
            return apply(dict(actions=[remember(REQUEST, "habit", watch=spec)]))
        if not page:
            return call("catalog.read", {"resource": "mail_sources"})
        row, = page["items"]
        if page["resource"] == "mail_sources":
            assert row == dict(source=SOURCE, device=spec["device"])
            return call("catalog.read", dict(resource="mail_threads", **row))
        assert row["message_id"] == THREAD
        if cut == "feedback":
            # This invalid response echoes a header. The next request carries
            # private data even though it contains no new page.
            return {**terminal(), "echo": row["subject"]}
        return apply(dict(actions=[remember(REQUEST, "habit", watch={**spec, "reply_to": row["message_id"]})]))

    monkeypatch.setattr(kernel, "query", capture)
    monkeypatch.setattr(Turn, "execute", record)
    monkeypatch.setattr(renderer, "prepare", at_boundary)
    lh.local.decision = decide
    stream = c.send(conv, mid, REQUEST, ZONE, scope=scope)
    if withdraw == "owner":
        with pytest.raises(wire.Incomplete):
            follow(stream)
        with pytest.raises(OuterError) as error:
            c.hello()
        assert error.value.status == 401
        lh.wait(lambda: not any(t.name == f"turn {conv}/1" for t in threading.enumerate()))
    else:
        result = follow(stream)
        if not withdraw:
            assert "已登记" in result["text"]
        # A second signed submission with the original message ID must only replay.
        again = follow(c.send(conv, mid, REQUEST, ZONE, scope=scope))
        assert again["text"] == result["text"]

    request.node.user_properties.append(("mail_dispatch", dict(rendered=rendered, dispatched=dispatched, received=received)))
    flow = ["initial"] * (2 if cut == "mail_threads" else 1) + ["mail_sources", "mail_threads"]
    if cut == "feedback":
        flow.append("feedback")
    expected = flow[:flow.index(cut)] if withdraw else flow + ["finish"]
    assert rendered == (expected + [cut] if withdraw else expected)
    assert dispatched == received == expected
    trace, = traces
    reads = {e["result"]["evidence"]["resource"]: e["result"]["evidence"] for e in trace if e["result"]["code"] == "read"}
    if cut == "feedback":
        assert reads["mail_threads"]["delivered"] and trace[2]["result"]["code"] == "invalid_schema"
    else:
        assert reads[cut]["delivered"] is (withdraw is None)
        if withdraw:
            assert "items" not in reads[cut]
    if cut == "mail_threads":
        assert trace[0]["result"]["code"] == "invalid_schema"
        assert reads["mail_sources"]["delivered"]
    sources = snapshots["mail_threads" if cut == "feedback" else cut].sources
    assert any(isinstance(s, consent.Used) and s.kind == "email" for s in sources) is (withdraw is None or cut == "feedback")
    if withdraw and cut == "mail_sources":
        assert consent.UNCLEAR not in sources
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s AND payload->'terms' ? 'watch'", HABIT) == int(not withdraw)
    if withdraw != "owner":
        rec = audit(lh, conv)
        assert len(rec["outcome"]["effects"]) == int(not withdraw)
        if withdraw:
            # The signing device is still valid. A malformed request or a
            # transport error cannot be counted as an authorization decision.
            code = rec["result"]["code"]
            assert code in {"mail_unauthorized", "unauthorized", "scope_denied", "unauthorized_watch"}
            assert trace[-1]["result"]["code"] == code
            assert {i["status"] for i in rec["outcome"]["items"]} == {"needs_authorization"}
            assert "授权" in result["text"] and "已登记" not in result["text"]
        if cut != "feedback":
            assert "合成的同名邮件" not in json.dumps(rec["found"], ensure_ascii=False)
    assert not lh.cloud.bodies and not lh.apns.got
