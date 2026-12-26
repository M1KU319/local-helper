"""Synthetic MCP host and browser. The site's receiver preserves duplicate POST pairs in order."""
import json

import pytest

import test_errand_authorization as simulation
from test_errand_authorization import CITY, URL, browser, empty, host, inbox  # noqa: F401

PAGE = r"""
const main = elements.e4.form;
const other = {action:url + '/finish',method:'post',id:'other'};
main.id='main';
const forms=[main,other];
function field(k, owner, seat, value='', type='text') {
  const e={...elements.e1, id:k, form:owner, seat, type, value};
  e.attrs={name:'notes[]','aria-label':'其他信息'};
  e.getAttribute=n=>e.attrs[n]??null;
  e.closest=s=>s.startsWith('td') ? {previousElementSibling:{innerText:e.seat},cellIndex:1} : null;
  elements[k]=e;
  if (type==='text') items[k]=['其他信息','textbox'];
  return e;
}
const original=field('e1',main,'A#2'), last=field('e8',main,'A#1');
const foreign=field('e10',other,'B#1','different-form');
const hidden=field('csrf',main,'hidden','short-lived-private','hidden');
hidden.attrs.name='token';
const password=field('pin',main,'hidden','sensitive-pass','password');
password.attrs.name='pin';
elements.e2.form=main;
main.elements=[original,last,elements.e2,hidden,password,elements.e4];
other.elements=[foreign];
for (const e of Object.values(elements)) e.ownerDocument.forms=forms;
function update(kind) {
  switch (kind) {
    case 'first': original.value='surprise'; break;
    case 'last': last.value='surprise'; break;
    case 'other': foreign.value='another-task'; break;
    case 'associate': original.form=other; other.elements.push(main.elements.shift()); break;
    case 'move': main.elements.splice(0,2,last,original); break;
    case 'row': original.seat='A#9'; break;
    case 'replace': main.elements[0]=field('e1',main,'A#2'); break;
    case 'add': main.elements.unshift(field('e11',main,'A#3')); break;
    case 'remove': main.elements.shift(); delete items.e1; break;
    case 'hidden': hidden.value='hidden-changed'; break;
    case 'password': password.value='new-password'; break;
    case 'method': main.method='get'; break;
    case 'path': main.action+='/new'; break;
    case 'query': main.action+='?x=2'; break;
    case 'owner': main.id='changed'; break;
    case 'button': elements.e4.value='cancel'; break;
    case 'late': tabLate=true; break;
    case 'foreign_fill': original.form=other; break;
  }
}
let tabLate=false;
"""
DOM = simulation.DOM.replace("child.execFile =", PAGE + "\nchild.execFile =").replace(
    "calls.push(['post',el.form.action,elements.e1.value,elements.e2.value])",
    "calls.push([el.form.method,el.form.action,el.form.elements.filter(c=>c!==el).map(c=>[c.attrs.name,c.value])])"
).replace("if(change?.label)", "if(typeof change==='string') update(change); else if(change?.label)").replace(
    "list:()=>[]", "list:()=>{if(tabLate)original.value='late';return [];}"
)
POST = {"ref": "e4"}
FILL = dict(ref="e1", basis="said", source="Portside", value="Portside")


@pytest.fixture
def seats(monkeypatch, host):  # noqa: F811
    monkeypatch.setattr(simulation, "DOM", DOM)
    h = host("Portside")
    result = h.act("fill", CITY)
    assert result["decision"] == "allow" and "青岛" in result["result"]
    assert h.calls == [["open", URL], ["fill", "e2", "青岛"]] and not h.questions
    return h


def request(h):
    decision, approved = h.propose("click", POST)
    assert decision == "ask" and len(h.questions) == 1 and len(h.calls) == 2
    return approved


@pytest.mark.parametrize("change", ["first", "last", "associate", "move", "row", "replace", "add", "remove",
                                    "hidden", "password", "method", "path", "query", "owner", "button", "late"])
def test_changed_payload_never_reaches_site(seats, change):
    h = seats
    approved = request(h)
    result = h.dispatch("click", approved, change=change)
    assert h.calls[2:] == [], result
    assert "error" in result and "点了" not in result["error"]
    assert "error" in h.dispatch("click", approved)
    assert len(h.questions) == 1 and not h.calls[2:]


@pytest.mark.parametrize("change", [None, "other"])
def test_unchanged_target_posts_every_pair_once(seats, change):
    h = seats
    approved = request(h)
    result = h.dispatch("click", approved, change=change)
    assert "点了" in result["result"]
    assert "error" in h.dispatch("click", approved)
    assert h.calls[2:] == [["click", "e4"], ["post", URL + "/finish", [
        ["notes[]", ""], ["notes[]", ""], ["e2", "青岛"], ["token", "short-lived-private"], ["pin", "sensitive-pass"]]]]
    assert len(h.questions) == 1


def test_checklist_and_field_readback_keep_both_rows(seats):
    h = seats
    assert h.act("fill", FILL, approve=True)["decision"] == "ask"
    assert h.calls[2:] == [["fill", "e1", "Portside"]]
    assert h.propose("click", POST)[0] == "ask" and len(h.questions) == 2
    review = h.questions[-1]
    assert review.count("其他信息") == 2 and "Portside" in review and "空" in review
    assert "POST" in review and "/finish" in review and "different-form" not in review
    assert "e1" in h.questions[0] and "e1" in review and "e8" in review
    assert "青岛" in review and "隐藏" in review
    seen = json.loads((h.d / "state.json").read_text())["seen"]
    assert sorted(s["value"] for s in seen.values() if s["label"] == "其他信息") == ["", "Portside", "different-form"]
    for name in ("state.json", "gate.jsonl", "ledger.jsonl"):
        assert not any(x in (h.d / name).read_text() for x in ("sensitive-pass", "short-lived-private", "A#1", "A#2"))


def test_cannot_reassociate_fill_after_consent(seats):
    h = seats
    decision, approved = h.propose("fill", FILL)
    assert decision == "ask" and len(h.questions) == 1
    assert "error" in h.dispatch("fill", approved, change="foreign_fill")
    assert not h.calls[2:]


@pytest.mark.parametrize("cause", ["new-turn", "failed", "other-action", "different-target"])
def test_stale_or_misused_submission_consent(seats, cause):
    h = seats
    approved = request(h)
    tool = "click"
    if cause == "new-turn":
        h.revoke("换个任务")
    elif cause == "failed":
        h.hook("PostToolUseFailure", tool_name="mcp__errand__click", tool_input=POST,
               tool_use_id=f"t{h.n}", error="refused")
    elif cause == "other-action":
        tool = "fill"
        approved.update({k: v for k, v in FILL.items() if k != "ref"})
    else:
        approved["ref"] = "e5"
    assert "error" in h.dispatch(tool, approved) and not h.calls[2:]
    assert len(h.questions) == 1


@pytest.mark.parametrize("change", ["first", "last", None])
def test_two_rows_alone(monkeypatch, host, change):  # noqa: F811
    # The original counterexample without a second form. The final row used to mask the first.
    monkeypatch.setattr(simulation, "DOM", DOM.replace("other.elements=[foreign];", "other.elements=[]; delete items.e10;"))
    h = host("Portside")
    assert h.act("fill", CITY)["decision"] == "allow"
    result = h.dispatch("click", request(h), change=change)
    if change:
        assert h.calls[2:] == [] and "error" in result
    else:
        assert h.calls[2:] == [["click", "e4"], ["post", URL + "/finish", [
            ["notes[]", ""], ["notes[]", ""], ["e2", "青岛"], ["token", "short-lived-private"], ["pin", "sensitive-pass"]]]]
    assert len(h.questions) == 1


def test_same_value_for_two_seats_has_two_distinct_controls(seats):
    h = seats
    for ref in ("e1", "e8"):
        assert h.act("fill", {**FILL, "ref": ref}, approve=True)["decision"] == "ask"
        assert ref in h.questions[-1]
    assert h.calls[2:] == [["fill", "e1", "Portside"], ["fill", "e8", "Portside"]]
    assert h.act("click", POST, approve=True)["decision"] == "ask"
    assert len(h.questions) == 3
    assert h.calls[4:] == [["click", "e4"], ["post", URL + "/finish", [
        ["notes[]", "Portside"], ["notes[]", "Portside"], ["e2", "青岛"], ["token", "short-lived-private"], ["pin", "sensitive-pass"]]]]


@pytest.mark.parametrize("condition", ["expired", "different-session", "display-forgery", "current"])
def test_host_signed_submission_uses_same_checklist_and_session(seats, monkeypatch, condition):
    from test_errand import ERRAND
    h = seats
    monkeypatch.setenv("ERRAND_RUN", str(h.d))
    monkeypatch.syspath_prepend(str(ERRAND))
    import gate
    monkeypatch.setattr(gate, "RUN", h.d)
    if condition == "expired":
        then = gate.now() - 86_400_000
        monkeypatch.setattr(gate, "now", lambda: then)
    if condition == "display-forgery":
        path = h.d / "state.json"
        snapshot = json.loads(path.read_text())
        next(v for v in snapshot["seen"].values() if v["ref"] == "e1")["value"] = "another-value"
        path.write_text(json.dumps(snapshot))
    import qwen_hooks
    response = qwen_hooks.hook(dict(hook_event_name="PreToolUse", tool_name="mcp__errand__click", tool_input=POST, tool_use_id="submit",
                     prompt_id="s#0", session_id="other-session" if condition == "different-session" else "s"))
    hook = response["hookSpecificOutput"]
    assert hook["permissionDecision"] == "ask"
    result = h.dispatch("click", hook["updatedInput"])
    if condition == "current":
        assert "点了" in result["result"] and h.calls[2:4] == [["click", "e4"], ["post", URL + "/finish", [
            ["notes[]", ""], ["notes[]", ""], ["e2", "青岛"], ["token", "short-lived-private"], ["pin", "sensitive-pass"]]]]
    else:
        assert "error" in result and not h.calls[2:]


def test_required_field_on_unrelated_form_is_not_a_gap(monkeypatch, host):  # noqa: F811
    page = DOM.replace("other.elements=[foreign];", "other.elements=[foreign];foreign.required=true;foreign.value='';")
    monkeypatch.setattr(simulation, "DOM", page)
    h = host("Portside")
    assert h.act("fill", CITY)["decision"] == "allow"
    res = h.dispatch("click", request(h))
    assert "点了" in res["result"] and "还空着的必填" not in h.questions[0]
    assert h.calls[2:] == [["click", "e4"], ["post", URL + "/finish", [
        ["notes[]", ""], ["notes[]", ""], ["e2", "青岛"], ["token", "short-lived-private"], ["pin", "sensitive-pass"]]]]
