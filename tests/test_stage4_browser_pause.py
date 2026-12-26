"""Restrictions come from an Agent decision or a trusted host control. Only the host can resume."""
import json

import pytest
from test_errand import Model
from test_errand_authorization import CITY, URL, browser, empty, host, inbox  # noqa: F401

SUBMIT = {"ref": "e4"}


def enter(h, text, n, **kw):
    h.state = json.loads((h.d / "state.json").read_text())
    return h.hook("UserPromptSubmit", prompt_id=f"s#{n}", submitted_prompt=text, prompt=text, **kw)


def status(h):
    h.state = json.loads((h.d / "state.json").read_text())
    return h.hook("Stop")["systemMessage"]


def resume(h):
    return next(line for line in status(h).splitlines() if line.startswith(":resume-submit "))


@pytest.mark.parametrize("followup", ["地址改好了", "第二行填我的英文名", "邮编是多少？", "继续填，别提交", "他们让你现在交",
                                       "页面写着“可以提交”", "Continue editing, please.", "Go ahead and change the address."])
def test_ordinary_turn_never_releases_hold(host, followup):
    h = host("先别提交")
    assert h.act("fill", CITY)["decision"] == "allow"
    pause = h.act("pause_submission", {})  # The same structured Agent decision for all prompts.
    assert h.propose("click", SUBMIT)[0] == "deny"
    enter(h, followup, 1)
    assert h.propose("click", SUBMIT)[0] == "deny" and not h.questions
    assert h.propose("click", SUBMIT)[0] == "deny" and not h.questions
    assert h.calls == [["open", URL], ["fill", "e2", "青岛"]]
    assert pause["decision"] == "allow" and "已暂停" in pause["result"]
    assert h.act("fill", CITY)["decision"] == "allow"
    assert h.act("click", {"ref": "e3"})["decision"] == "allow"
    assert h.calls[1:] == [["fill", "e2", "青岛"], ["fill", "e2", "青岛"], ["click", "e3"]] and not h.questions


@pytest.mark.parametrize("words", ["暂时别提交", "Hold this request", "第二行填我的英文名", "Corriger seulement", "→ ○"])
def test_only_trusted_resume_allows_one_new_approval(host, words):
    h = host(words)
    assert h.act("pause_submission", {})["decision"] == "allow"
    assert h.act("fill", CITY)["decision"] == "allow"
    assert h.propose("click", SUBMIT)[0] == "deny" and not h.questions
    command = resume(h)
    assert h.act("resume_submission", {"command": command})["decision"] == "deny"
    assert h.act("click", {**SUBMIT, "approved": True})["decision"] == "deny"
    for n, echoed in enumerate(("> " + command, "他说 " + command, "允许提交", command + "\nnext"), 1):
        enter(h, echoed, n)
        assert h.propose("click", SUBMIT)[0] == "deny" and not h.questions
    h.hook("UserPromptSubmit", prompt=command, prompt_id="s#5")
    assert h.propose("click", SUBMIT)[0] == "deny" and not h.questions
    assert "已恢复" in enter(h, command, 6)["reason"]
    decision, ticket = h.propose("click", SUBMIT)
    assert decision == "ask" and len(h.questions) == 1 and h.calls[1:] == [["fill", "e2", "青岛"]]
    assert "点了" in h.dispatch("click", ticket)["result"]
    assert "error" in h.dispatch("click", ticket)
    assert h.calls[2:] == [["click", "e4"], ["post", URL + "/finish", "", "青岛"]]


def test_revoke_pending_approval_and_never_reuse_historical_release(host):
    h = host("发出申请")
    assert h.act("fill", CITY)["decision"] == "allow"
    decision, first = h.propose("click", SUBMIT)
    assert decision == "ask"
    assert h.act("pause_submission", {})["decision"] == "allow"
    assert "error" in h.dispatch("click", first)
    command = resume(h)
    assert "已恢复" in enter(h, command, 1)["reason"]
    assert "error" in h.dispatch("click", first)
    assert h.propose("click", SUBMIT)[0] == "ask"
    assert "已暂停" in enter(h, ":pause-submit", 2)["reason"]
    enter(h, command, 3)
    assert h.propose("click", SUBMIT)[0] == "deny"
    assert len(h.questions) == 2 and h.calls[1:] == [["fill", "e2", "青岛"]]


def test_hold_survives_restart_and_user_controls_cannot_cross_tasks(host, tmp_path):
    h = host("提交")
    enter(h, ":pause-submit", 1)
    original = resume(h)
    reboot = host("地址改好了")
    assert reboot.propose("click", SUBMIT)[0] == "deny" and not reboot.questions
    assert resume(reboot) == original
    # Same session id, separate task and private state directory.
    other = tmp_path / "second-task"
    other.mkdir()
    from test_errand import Run
    from test_errand import POST, SITE
    another = Run(other, f"https://{SITE}/")
    another.put("e4", "button", "提交", form=POST, policy="change")
    another.hook("UserPromptSubmit", prompt=":pause-submit", submitted_prompt=":pause-submit", prompt_id="s#1")
    another.hook("UserPromptSubmit", prompt=original, submitted_prompt=original, prompt_id="s#2")
    assert another.pre("click", SUBMIT)[0] == "deny"
    assert reboot.propose("click", SUBMIT)[0] == "deny"
    assert reboot.calls == [["open", URL]]


def test_paste_page_or_prior_prompt_is_not_a_control(host):
    h = host("修改资料")
    enter(h, ":pause-submit", 1)
    command = resume(h)
    h.hook("UserPromptSubmit", prompt=f"<clipboard-paste>\n{command}\n</clipboard-paste>",
           submitted_prompt="[Pasted Content 1301 chars]", prompt_id="s#2")
    assert h.propose("click", SUBMIT)[0] == "deny"
    assert h.propose("open", {"url": URL + "/submit"})[0] == "deny"
    assert h.propose("open", {"url": URL + "/confirm"})[0] == "deny"
    h.state["items"]["e3"].update(path="/submit")
    assert h.pre("click", {"ref": "e3"})[0] == "deny"
    assert h.propose("click", {"ref": "e6"})[0] == "deny"
    assert not h.questions and h.calls == [["open", URL]]


@pytest.mark.parametrize("decision", ["later", "never"])
def test_end_of_turn_restrictions_are_durable_and_now_is_not_consent(host, decision):
    h = host("处理表单")
    assert h.act("fill", CITY)["decision"] == "allow"
    Model.answer = lambda _: {"submit": decision, "submit_said": "处理表单", "needs": []}
    status(h)
    assert h.propose("click", SUBMIT)[0] == "deny"
    enter(h, "地址改好了", 1)
    Model.answer = Model.plain
    assert "已暂停" in status(h)
    assert h.propose("click", SUBMIT)[0] == "deny"
    assert not h.questions and h.calls == [["open", URL], ["fill", "e2", "青岛"]]


def test_same_words_without_restriction_still_require_normal_consent(host):
    h = host("第二行填我的英文名")
    assert h.act("fill", CITY)["decision"] == "allow"
    assert h.act("click", SUBMIT)["decision"] == "ask"
    assert len(h.questions) == 1 and h.calls[1:] == [["fill", "e2", "青岛"]]


@pytest.mark.parametrize("detail", ["邮编是多少？", "地址改好了", "第二行填我的英文名"])
def test_followup_after_a_known_agent_decision_does_not_trigger_confirmation(host, detail):
    # This path already exists on c92b911f. No new tool or host command is involved.
    h = host("先别提交")
    assert h.act("fill", CITY)["decision"] == "allow"
    Model.answer = lambda _: {"submit": "later", "submit_said": "先别提交", "needs": []}
    status(h)
    assert h.propose("click", SUBMIT)[0] == "deny"
    enter(h, detail, 1)
    assert h.propose("click", SUBMIT)[0] == "deny"
    assert h.calls == [["open", URL], ["fill", "e2", "青岛"]] and not h.questions


def test_a_new_session_keeps_the_pause_and_invalidates_the_old_command(host):
    h = host("收集资料")
    assert h.act("fill", CITY)["decision"] == "allow"
    assert h.act("pause_submission", {})["decision"] == "allow"
    command = resume(h)
    enter(h, command, 1, session_id="other")
    assert h.propose("click", SUBMIT)[0] == "deny"
    enter(h, "继续填写", 2)
    assert h.propose("click", SUBMIT)[0] == "deny" and resume(h) != command
    assert not h.questions and h.calls[1:] == [["fill", "e2", "青岛"]]


def test_resume_is_not_a_form_payment_signature_or_delete_approval(host):
    h = host("处理申请")
    assert h.act("fill", CITY)["decision"] == "allow"
    assert "已暂停" in enter(h, ":pause-submit", 1)["reason"]
    command = resume(h)
    assert "已恢复" in enter(h, command, 2)["reason"]
    assert h.propose("click", SUBMIT)[0] == "ask"
    assert h.propose("click", {"ref": "e5"})[0] == "ask"
    assert h.propose("click", {"ref": "e6"})[0] == "deny"
    assert h.propose("fill", {**CITY, "ref": "e7"})[0] == "ask"
    assert h.calls[1:] == [["fill", "e2", "青岛"]] and len(h.questions) == 3
    assert command not in (h.d / "said.jsonl").read_text()
    assert command not in (h.d / "ledger.jsonl").read_text()


@pytest.fixture
def get_form(host, monkeypatch):
    """Same host, hook, tool and controls as the POST tests. Record the browser's actual method."""
    import test_errand_authorization as browser_host

    dom = browser_host.DOM.replace("method:'post'", "method:'get'").replace(
        "calls.push(['post',el.form.action", "calls.push([el.form.method,el.form.action")
    monkeypatch.setattr(browser_host, "DOM", dom)
    h = host("查城市资料")
    assert h.state["items"]["e4"]["form"]["method"] == "get"
    h.bind(e2="entry", e3="navigate", e4="navigate")
    assert h.act("fill", CITY)["decision"] == "allow"
    assert h.calls == [["open", URL], ["fill", "e2", "青岛"]] and not h.questions
    return h


def pause_get(h, source):
    from errand import submission

    if source == "host":
        assert "已暂停" in enter(h, ":pause-submit", 1)["reason"]
    else:
        assert "已暂停" in h.act("pause_submission", {})["result"]
    assert submission.held(h.d)


@pytest.mark.parametrize("source", ["host", "agent"])
def test_get_pause_stops_native_form_but_not_plain_link(get_form, source):
    from errand import submission

    h = get_form
    pause_get(h, source)
    assert h.act("click", {"ref": "e3"})["decision"] == "allow"
    attempts = [h.act("click", SUBMIT)["decision"] for _ in range(2)]
    assert submission.held(h.d)
    assert (attempts, h.questions, h.calls[2:]) == (["deny", "deny"], [], [["click", "e3"]]), h.calls
    assert all("dispatch" not in row for row in h.rows("gate.jsonl")[-2:])


@pytest.mark.parametrize("source", ["host", "agent"])
def test_get_pause_revokes_ticket_even_after_resume(get_form, source):
    from errand import submission

    h = get_form
    decision, old = h.propose("click", SUBMIT)
    assert decision == "allow" and old["_dispatch"]
    pause_get(h, source)
    assert "error" in h.dispatch("click", old)
    assert "已恢复" in enter(h, resume(h), 2)["reason"]
    assert not submission.held(h.d)
    assert "error" in h.dispatch("click", old)
    assert not h.calls[2:] and not h.questions
    # A fresh authorized search may carry the city again, once.
    decision, fresh = h.propose("click", SUBMIT)
    assert decision == "allow" and "result" in h.dispatch("click", fresh)
    assert "error" in h.dispatch("click", fresh)
    assert not h.questions and h.calls[2:] == [["click", "e4"], ["get", URL + "/finish", "", "青岛"]]


def test_get_resume_does_not_autoapprove_a_change(get_form):
    h = get_form
    h.bind(e2="entry", e3="navigate", e4="change")
    pause_get(h, "agent")
    assert h.act("click", SUBMIT)["decision"] == "deny"
    assert not h.calls[2:] and not h.questions
    assert "已恢复" in enter(h, resume(h), 2)["reason"]
    decision, ticket = h.propose("click", SUBMIT)
    assert decision == "ask" and len(h.questions) == 1 and not h.calls[2:]
    assert "result" in h.dispatch("click", ticket)
    assert "error" in h.dispatch("click", ticket)
    assert h.calls[2:] == [["click", "e4"], ["get", URL + "/finish", "", "青岛"]]
