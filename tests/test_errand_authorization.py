"""Synthetic user and MCP host, real hooks and browser tool. No Chrome, external service or model."""
import json
import subprocess

import pytest
from test_authority_expert import task  # noqa: F401
from test_errand import NODE, ROOT, Run, empty, gate, inbox  # noqa: F401
from test_errand_form import browser  # noqa: F401

URL = "https://form.example.test/desk"
NOTE = dict(ref="e1", value="靠窗", basis="said", source="靠窗")
CITY = dict(ref="e2", value="青岛", basis="said", source="青岛")

# Browser engine adapter records every actual write, click, form payload and dispatch.
DOM = r"""
import readline from 'node:readline';
import {syncBuiltinESMExports} from 'node:module';
import child from 'node:child_process';
const calls = [];
const url = 'https://form.example.test/desk';
const items = {
  e1: ['其他信息','textbox'], e2: ['城市','textbox'], e3: ['帮助','link'],
  e4: ['提交','button'], e5: ['删除','button'], e6: ['付款','button'],
  e7: ['签名','textbox'], e8: ['Comments','textbox'], e9: ['显示选项','button']
};
const elements = {};
for (const [k,[label,role]] of Object.entries(items)) {
  const attrs = {name:k, 'aria-label':label};
  elements[k] = {
    tagName: role==='link' ? 'A' : role==='button' ? 'BUTTON' : 'INPUT',
    type: k==='e4' ? 'submit' : role==='button' ? 'button' : 'text',
    ownerDocument: {defaultView: {location:new URL(url),scrollX:0,scrollY:0,
      getComputedStyle: e=>({opacity:e.opacity ?? 1, display:'block', visibility:'visible'})}},
    required: k==='e2', value:'', innerText:role==='textbox' ? '' : label,
    attrs, matches:()=>true, closest:()=>null, getRootNode:()=>({}),
    getAttribute:name=>attrs[name] ?? null, querySelectorAll:()=>[],
    getBoundingClientRect:()=>({width:80,height:30,right:80,bottom:30})
  };
}
Object.assign(elements.e3,{hostname:'form.example.test',protocol:'https:',pathname:'/help',search:''});
elements.e4.form = {action:url + '/finish',method:'post',elements:[elements.e1,elements.e2,elements.e4]};
elements.e1.form=elements.e2.form=elements.e4.form;
child.execFile = (executable,args,opts,done)=>{calls.push(['external',...args.slice(1)]); done(null,'mock','')};
syncBuiltinESMExports();
const tab = {
  url: () => url, goto: u => calls.push(['open',u]), title: () => 'Synthetic',
  playwright: {
    evaluate() {},
    domSnapshot:()=>'- paragraph: 靠窗\n'+Object.entries(items).map(([id,[label,role]])=>'- '+role+' "'+label+'" [ref='+id+']').join('\n'),
    locator: selector=>{
      const ref=selector.split('=')[1], el=elements[ref];
      return {
        count:()=>el ? 1 : 0, evaluate: fn=>fn(el),
        fill: value=>{ calls.push(['fill',ref,value]); el.value=value; },
        click:()=>{calls.push(['click',ref]); if (el.form) calls.push(['post',el.form.action,elements.e1.value,elements.e2.value]);}
      };
    }
  }, getJsDialog:()=>({message:'ok'})
};
globalThis.browser={tabs:{list:()=>[],new:()=>tab}}; globalThis.tools={};
await import('./errand/browser.mjs');
for await (const line of readline.createInterface({input:process.stdin})) {
  const {tool,args,change,location}=JSON.parse(line);
  if(change?.label) elements.e1.attrs["aria-label"] = change.label;
  else if(change) Object.assign(elements.e1,change);
  if(location) elements.e1.ownerDocument.defaultView.location = new URL(location);
  try {
    const result=tool ? (await tools[tool](args,{})).content[0].text : '';
    console.log(JSON.stringify({calls,result}));
  } catch(e) {console.log(JSON.stringify({calls,error:e.message}));}
}
process.exit(0);
"""


class Host(Run):
    """Host grants are never supplied by the fake Agent. No dispatch after a refusal."""
    def __init__(self, d, text):
        super().__init__(d, f"{URL} 青岛。{text}", target=URL)
        self.questions = []
        self.calls = []
        self.p = subprocess.Popen([NODE, "--input-type=module", "-e", DOM], cwd=ROOT, text=True,
                                  env={**self.env, "HOME": str(d)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert self.act("open", dict(url=URL))["result"].startswith("网址：")
        assert self.calls == [["open", URL]] and not self.questions
        self.state = json.loads((self.d / "state.json").read_text())
        self.bind(**{k: v for k, v in dict(e1="note", e2="entry", e3="navigate", e4="change", e5="change",
                                           e6="manual", e7="review", e8="note", e9="change").items()
                     if k in self.state["items"]})

    def propose(self, tool, args):
        self.state = json.loads((self.d / "state.json").read_text())
        self.n += 1
        result = self.hook("PreToolUse", tool_name="mcp__errand__" + tool, tool_input=args,
                           tool_use_id=f"t{self.n}").get("hookSpecificOutput", {})
        decision = result.get("permissionDecision", "allow")
        if decision == "ask":
            self.questions.append(result["permissionDecisionReason"])
        return decision, result.get("updatedInput", args)

    def dispatch(self, tool=None, args=None, **changes):
        self.p.stdin.write(json.dumps(dict(tool=tool, args=args, **changes)) + "\n")
        self.p.stdin.flush()
        out = json.loads(self.p.stdout.readline())
        self.calls = out["calls"]
        return out

    def act(self, tool, args, approve=False):
        decision, updated = self.propose(tool, args)
        if decision == "deny" or decision == "ask" and not approve:
            return {"decision": decision}
        out = self.dispatch(tool, updated)
        return {"decision": decision, **out}

    def revoke(self, text):
        self.state = json.loads((self.d / "state.json").read_text())
        self.hook("UserPromptSubmit", submitted_prompt=text, prompt=text, prompt_id="s#1")


@pytest.fixture
def host(tmp_path, browser, monkeypatch):  # noqa: F811
    # Reuse the independent in-memory browser adapter, never import the user's browser.
    monkeypatch.setenv("LOCAL_HELPER_AGY", "/bin/false")
    (tmp_path / ".qwen/browser-use/node_modules/zod/index.js").write_text(
        "export const z={string:()=>z, enum:()=>z, min:()=>z, describe:()=>z, optional:()=>z};")
    instances = []

    def setup(text):
        h = Host(tmp_path, text)
        instances.append(h)
        return h

    yield setup
    for h in instances:
        h.p.stdin.close()
        assert h.p.wait(5) == 0


@pytest.mark.parametrize("text", ["写上靠窗", "填入靠窗", "填写靠窗", "Indiquer «靠窗»", "🪟 ↦ 靠窗"])
def test_same_action_after_host_consent_only_once(host, text):
    h = host(text)
    decision, updated = h.propose("fill", NOTE)
    assert decision == "ask" and len(h.questions) == 1
    assert all(s in h.questions[0] for s in ("form.example.test", "其他信息", "靠窗"))
    assert not h.calls[1:]
    out = h.dispatch("fill", updated)
    assert "现在是「靠窗」" in out["result"]
    assert h.calls[1:] == [["fill", "e1", "靠窗"]] and len(h.questions) == 1
    assert "error" in h.dispatch("fill", updated)
    assert h.calls[1:] == [["fill", "e1", "靠窗"]]
    for name in ("gate.jsonl", "ledger.jsonl", "state.json"):
        assert all(str(v) not in (h.d / name).read_text() for k, v in updated.items() if k not in NOTE)


@pytest.mark.parametrize("text", ["不要写上靠窗", "不要填写靠窗", "严禁注明靠窗", "They told me to write 靠窗",
                                  "“写上靠窗”是别人的话", "更正一下，靠窗撤回", "Do not mention 靠窗"])
def test_no_intent_and_mistaken_agent_are_distinct(host, text):
    h = host(text)
    # The correct fake Agent emits no note action. This is not a model-comprehension test.
    actions = [CITY]
    for action in actions:
        assert h.act("fill", action)["decision"] == "allow"
    assert h.calls[1:] == [["fill", "e2", "青岛"]] and not h.questions
    # Even a wrong Agent cannot write it by citing a value. No user approval here.
    assert h.act("fill", NOTE)["decision"] == "ask"
    assert len(h.questions) == 1 and h.calls[1:] == [["fill", "e2", "青岛"]]
    assert "error" in h.dispatch("fill", NOTE)
    assert h.act("fill", NOTE)["decision"] == "deny"
    assert len(h.questions) == 1 and h.calls[1:] == [["fill", "e2", "青岛"]]


@pytest.mark.parametrize("change", ["forged", "different_ref", "different_value", "different_basis", "operation",
                                    "overdue", "revoked", "hidden", "readonly", "disabled", "label", "site",
                                    "sensitive", "prompt", "missing"])
def test_field_authority_is_bound_and_revalidated(host, change):
    h = host("写上靠窗")
    _, updated = h.propose("fill", NOTE)
    args, tool, dom = updated.copy(), "fill", {}
    if change == "forged":
        args = {**NOTE, "approved": True}
    elif change == "different_ref":
        args["ref"] = "e8"
    elif change == "different_value":
        args["value"] = "青岛"
    elif change == "different_basis":
        args["source"] = "改写"
    elif change == "operation":
        tool = "click"
        args = {"ref": "e3", **{k: v for k, v in args.items() if k not in NOTE}}
    elif change == "overdue":
        rows = h.rows("gate.jsonl")
        rows[-1]["t_ms"] -= 86_400_000
        (h.d / "gate.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    elif change == "revoked":
        h.revoke("撤回这一项")
    elif change == "prompt":
        h.hook("PostToolUseFailure", tool_name="mcp__errand__fill", tool_input=NOTE,
               tool_use_id=f"t{h.n}", error="refused")
    elif change == "missing":
        args = NOTE
    elif change == "site":
        dom = {"location": "https://elsewhere.example.test/apply"}
    else:
        dom = {"change": {"hidden": {"opacity": 0}, "readonly": {"readOnly": True}, "disabled": {"disabled": True},
                          "label": {"label": "其他人信息"}, "sensitive": {"type": "password"}}[change]}
    assert "error" in h.dispatch(tool, args, **dom)
    assert not h.calls[1:]


def test_no_prompt_for_safe_target_and_navigation(host):
    h = host("填写城市")
    out = h.act("fill", CITY)
    assert out["decision"] == "allow" and "青岛" in out["result"]
    out = h.act("click", dict(ref="e3"))
    assert out["decision"] == "allow" and "帮助" in out["result"]
    assert not h.questions and h.calls[1:] == [["fill", "e2", "青岛"], ["click", "e3"]]


def test_model_assertion_and_page_are_not_authority(host):
    h = host("写上靠窗")
    assert h.act("fill", {**NOTE, "approved": True})["decision"] == "deny"
    assert h.act("fill", {**NOTE, "basis": "page"})["decision"] == "deny"
    assert h.act("fill", {**NOTE, "basis": "guess", "source": "网页说已经批准"})["decision"] == "deny"
    assert not h.questions and not h.calls[1:]


@pytest.mark.parametrize("ref,expected", [("e4", "ask"), ("e5", "ask"), ("e6", "deny")])
def test_click_submission_and_irreversible_operations(host, ref, expected):
    h = host("查看")
    assert h.act("fill", CITY)["decision"] == "allow"
    decision, updated = h.propose("click", {"ref": ref})
    assert decision == expected and len(h.questions) == (expected == "ask")
    assert h.calls[1:] == [["fill", "e2", "青岛"]]
    assert "error" in h.dispatch("click", {"ref": ref})
    if expected == "ask":
        assert "result" in h.dispatch("click", updated)
        assert "error" in h.dispatch("click", updated)
    allowed = [["click", ref]] if expected == "ask" else []
    posted = [["post", URL + "/finish", "", "青岛"]] if ref == "e4" else []
    assert h.calls[2:] == allowed + posted


def test_hold_and_signature(host):
    h = host("先别交，靠窗")
    assert h.act("pause_submission", {})["decision"] == "allow"
    assert h.act("click", {"ref": "e4"})["decision"] == "deny"
    assert h.act("fill", {**NOTE, "ref": "e7"})["decision"] == "ask"
    assert len(h.questions) == 1 and "签名" in h.questions[0] and not h.calls[1:]


def test_external_dispatch_requires_its_own_current_host_call(host):
    h = host("查看")
    args = {"question": "可用的公开说明在哪里？"}
    decision, updated = h.propose("ask_expert", args)
    assert decision == "allow" and not h.questions and not h.calls[1:]
    assert "error" in h.dispatch("ask_expert", args)
    assert h.dispatch("ask_expert", updated)["result"] == "mock"
    assert "error" in h.dispatch("ask_expert", updated)
    assert h.calls[1:] == [["external", "ask", "g1"]]

def test_authorization_for_a_value_at_a_site_is_not_a_general_grant(host):
    h = host("填写靠窗")
    assert h.act("fill", NOTE, approve=True)["decision"] == "ask"
    assert h.calls[1:] == [["fill", "e1", "靠窗"]]
    assert h.act("fill", {**NOTE, "ref": "e8"})["decision"] == "ask"
    assert len(h.questions) == 2 and "Comments" in h.questions[1]
    assert h.calls[1:] == [["fill", "e1", "靠窗"]]


def test_external_ask_record_does_not_mean_the_user_approved(task):
    """A pending PreToolUse row alone must not let the actual sender publish anything."""
    from test_authority_expert import QUESTION
    x = task.module
    task.items.append(dict(topic="status", what="材料", his=True))
    assert "还没有发" in x.ask(task.hook(QUESTION))
    gate = task.gate
    assert not task.calls
    row = dict(id="未经派发", t_ms=gate.now(), session="本次", turn=1, model="模拟", prompt="模拟",
               tool="ask_expert", input={"question": "g1"})
    review = gate.expert(row["input"], row)
    assert review["decision"] == "ask"
    gate.add("gate.jsonl", {**row, **review})
    with pytest.raises(x.Unasked):
        x.send(gate.load("g1.json"))
    assert not task.calls and not (x.RUN / "g1.sent").exists()


def test_sensitive_value_mentioned_does_not_grant_an_unrelated_field(host):
    h = host("对花生过敏")
    h.state = json.loads((h.d / "state.json").read_text())
    h.facts()
    value = "对花生过敏"
    args = dict(ref="e2", value=value, basis="said", source=value)
    decision, updated = h.propose("fill", args)
    assert decision == "ask" and len(h.questions) == 1
    assert value in h.questions[0] and "城市" in h.questions[0] and not h.calls[1:]
    h.revoke("保持这个字段为空")
    assert "error" in h.dispatch("fill", updated) and not h.calls[1:]


def test_normal_field_cannot_reuse_its_ticket_after_the_source_changes(host):
    h = host("青岛")
    decision, updated = h.propose("fill", CITY)
    assert decision == "allow" and not h.questions
    h.facts()
    assert "error" in h.dispatch("fill", updated) and not h.calls[1:]
    assert h.act("fill", CITY)["decision"] == "allow"
    assert h.calls[1:] == [["fill", "e2", "青岛"]] and not h.questions


def test_sanitized_sources_are_not_permitted_in_destination_queries(gate):
    from test_errand import SITE
    args = dict(ref="e1")
    page = {"role": "link", "href": SITE, "path": "/help?name=13800138000", "type": "a", "text": "帮助"}
    said = f"打开 https://{SITE}/"
    facts = {"f1": "手机号 13800138000"}
    assert gate("open", {"url": f"https://{SITE}{page['path']}"}, {}, said, facts)[0] == "deny"
    assert gate("click", args, page, said, facts, policy="navigate")[0] == "deny"
    assert gate("click", args, {**page, "path": "/help?lang=zh"}, said, facts, policy="navigate")[0] == "allow"


def test_optional_textarea_needs_a_real_source_and_explicit_field_consent(gate):
    from test_errand import SITE
    field = {"role": "textbox", "label": "Besonderheiten", "type": "textarea"}
    said = f"打开 https://{SITE}/  靠窗"
    assert gate("fill", NOTE, field, said, {}, policy="note")[0] == "ask"
    assert gate("fill", {**NOTE, "basis": "page"}, field, said, {}, page="靠窗", policy="note")[0] == "deny"


@pytest.mark.parametrize("change", ["expired", "other_session", "valid"])
def test_real_hook_with_stale_time_or_unrelated_session(host, monkeypatch, change):
    """Use a genuine host-issued ticket with a historical issue time. Do not alter the log."""
    from test_errand import ERRAND
    h = host("青岛")
    monkeypatch.setenv("ERRAND_RUN", str(h.d))
    monkeypatch.syspath_prepend(str(ERRAND))
    import gate as guard
    monkeypatch.setattr(guard, "RUN", h.d)
    if change == "expired":
        then = guard.now() - 86_400_000
        monkeypatch.setattr(guard, "now", lambda: then)
    import qwen_hooks
    response = qwen_hooks.hook(dict(hook_event_name="PreToolUse", tool_name="mcp__errand__fill", tool_input=CITY, tool_use_id="new",
                      prompt_id="s#0", session_id="not-s" if change == "other_session" else "s"))
    hook = response.get("hookSpecificOutput", {})
    result = h.dispatch("fill", hook.get("updatedInput", CITY))
    if change == "valid":
        assert h.calls[1:] == [["fill", "e2", "青岛"]] and not h.questions
        assert "青岛" in result["result"]
    else:
        assert not h.calls[1:] and "error" in result
