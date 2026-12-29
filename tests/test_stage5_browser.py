"""Real kernel, host, gate, Python MCP client and browser.mjs. No Chrome, agent or network."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_errand import NODE, inbox  # noqa: F401
from test_errand_authorization import CITY, DOM, URL, Host
from test_errand_form import browser  # noqa: F401

from errand import submission
from errand.driver import BrowserUse
from local_helper import auth
from local_helper.agent_tools.browser import BrowserSession, tools
from local_helper.agent_tools.host import Host as AgentHost
from local_helper.operations import grant


# Only replace the environment outside this project. The JS handler still has
# to describe the DOM and claim the exact dispatch ticket in a child process.
TRANSPORT = r"""
import readline from 'node:readline';
import fs from 'node:fs';
export class McpServer {
  registerTool(name, schema, run) { globalThis.tools[name] = run; }
  connect() {
    (async () => {
      for await (const line of readline.createInterface({input:process.stdin})) {
        const {id, method, params} = JSON.parse(line);
        if (id === undefined) continue;
        let result;
        if(method==='initialize') result={protocolVersion:params.protocolVersion,
           capabilities:{tools:{}},serverInfo:{name:'synthetic',version:'1'}};
        else if(method==='tools/list') result={tools:Object.keys(globalThis.tools).map(name=>({name,inputSchema:{type:'object'}}))};
        else {
          try { result=await globalThis.tools[params.name](params.arguments,{}); }
          catch(e) { result={isError:true,content:[{type:'text',text:e.message}]}; }
          fs.writeFileSync(process.env.ERRAND_RUN+'/actions.json', JSON.stringify(globalThis.calls));
        }
        console.log(JSON.stringify({jsonrpc:'2.0',id,result}));
      }
    })();
  }
}
"""


@pytest.fixture
def task(env, tmp_path, browser, request):  # noqa: F811
    modules = shutil.copytree(tmp_path / ".qwen/browser-use/node_modules", tmp_path / "modules")
    (modules / "@modelcontextprotocol/sdk/dist/esm/server/mcp.js").write_text(TRANSPORT)
    page = DOM.split("await import('./errand/browser.mjs');")[0]
    page = page.replace("const calls = [];", "const calls = globalThis.calls = [];")
    page = page.replace("domSnapshot:()=>", "domSnapshot:()=>content()+")
    page = page.replace("getJsDialog:()=>({message:'ok'})", "getJsDialog:()=>null")
    page = page.replace("evaluate() {},", "evaluate() {},waitForTimeout(){},waitForLoadState(){},")
    page = page.replace("list:()=>[],new:()=>tab", "list:()=>[{id:1}],new:()=>tab,finalize(){}")
    page = page.replace("const tab = {", "const tab = {id:1,")
    page = page.replace("calls.push(['click',ref]);", "calls.push(['click',ref]); current=ref;")
    if getattr(request, "param", None) == "search":
        page = page.replace("['城市','textbox']", "['搜索','searchbox']")
        page = page.replace("['显示选项','button']", "['第二页','tab']")
        page = page.replace("method:'post'", "method:'get'").replace("['post',el.form.action", "[el.form.method,el.form.action")
        page += "\nObject.assign(elements.e9,{tagName:'BUTTON',type:'button'});"
    page += r"""
import fs from 'node:fs';
let current = 'home';
const file = process.env.ERRAND_RUN + '/revision';
function content() {
 return '- paragraph: '+current+' '+(fs.existsSync(file)?fs.readFileSync(file,'utf8'):'')+'\n';
}
export const setupBrowserRuntime = () => ({browsers: {get: () => globalThis.browser}});
export function closeBrowserRuntime() {}
"""
    (modules / "@qwen-code/browser-use/dist/index.js").write_text(page)
    with env.pool.connection() as conn:
        device_id = auth.create_device(conn, "synthetic browser", "server")
        token = auth.create_token(conn, device_id, ["read", "write"])
    sessions = []

    def start(name="901-1001", *, approve=None, local_only=False, target=URL):
        path = tmp_path / name
        ledger = []
        host = BrowserSession(path, "session", device_id, ledger.extend,
                              driver=BrowserUse(path, node=Path(NODE), modules=modules), approve=approve)
        sessions.append(host)
        host.start("青岛。靠窗。", target=target)
        registered = tools(host)
        with env.pool.connection() as conn:
            grant(conn, token, tools=[t.name for t in registered], local_only=local_only)
        client = AgentHost(env.pool, registered).client(token)
        return host, client, ledger, token

    yield start
    for host in sessions:
        host.close()


def actions(host):
    path = host.run / "actions.json"
    return json.loads(path.read_text()) if path.exists() else []


def opened(host, client):
    opened = client.call("browser.open", {"url": URL})
    assert opened.state == "confirmed", opened
    assert actions(host) == [["open", URL]]
    return opened.data["version"]


def test_host_mcp_contract(task):
    host, client, ledger, _ = task()
    assert {t["name"] for t in client.list_tools()} == {
        "browser.open", "browser.observe", "browser.more", "browser.click", "browser.fill", "browser.pause"
    }
    version = opened(host, client)
    first = client.call("browser.observe", {"limit": 1})
    assert first.state == "confirmed" and first.data["source"] == "untrusted_page"
    assert first.data["version"] == version and first.data["next_offset"] == 1
    assert first.data["controls"][0]["ref"] == "e1"
    assert "home" in first.data["text"]
    more = client.call("browser.more", {"version": version, "offset": 1})
    assert more.data["next_offset"] is None and len(more.data["controls"]) == 8
    assert more.data["controls"][0]["ref"] == "e2"
    assert client.call("browser.more", {"version": version, "offset": 9}).code == "invalid_offset"
    host.bind(version, {"e2":"entry", "e3":"navigate"})
    filled = client.call("browser.fill", CITY | {"version":version})
    assert filled.state == "confirmed" and filled.data["readback_match"] is True
    assert filled.data["version"] != version
    clicked = client.call("browser.click", {"ref": "e3", "version":filled.data["version"]})
    assert clicked.state == "confirmed" and clicked.data["changed"]
    assert actions(host) == [["open", URL], ["fill", "e2", "青岛"], ["click", "e3"]]
    assert "e3" in client.call("browser.observe", {}).data["text"]
    assert {e["kind"] for e in ledger} >= {"errand.page", "errand.step", "errand.said"}
    assert '"_dispatch":' not in json.dumps(ledger)


def prepared(host, client):
    version = opened(host, client)
    host.bind(version, {"e4": "change", "e2": "entry", "e3": "navigate"})
    fill = client.call("browser.fill", CITY | {"version":version})
    assert fill.state == "confirmed", fill
    return dict(ref="e4", version=fill.data["version"])


def test_approval_does_not_mean_completed(task, env):
    from local_helper.agent_tools.browser import Control
    from local_helper.operations import approve

    host, client, ledger, token = task()
    submit = prepared(host, client)
    waiting = client.call("browser.click", submit)
    assert waiting.state == "waiting" and waiting.code == "approval_required"
    assert actions(host) == [["open", URL], ["fill", "e2", "青岛"]]
    view = host.preview(Control(**submit))
    assert view.target == URL + "/finish" and view.args == submit
    assert "青岛" in view.checklist and view.tool == "browser.click"
    with env.pool.connection() as conn:
        approve(conn, token, waiting.operation_id, view.tool, view.args, view.binding)
    done = client.call("browser.click", submit, waiting.operation_id)
    assert done.state == "unknown" and done.data["pending_submission"] is True, done
    expected = [["open", URL], ["fill", "e2", "青岛"], ["click", "e4"], ["post", URL + "/finish", "", "青岛"]]
    assert actions(host) == expected
    assert client.call("browser.click", submit, waiting.operation_id).replayed
    assert client.status(waiting.operation_id).state == "unknown"
    assert not client.result(waiting.operation_id).data
    current = client.call("browser.observe", {}).data["version"]
    assert client.call("browser.click", submit | {"version": current}).code == "pending_submission"
    assert actions(host) == expected
    with env.pool.connection() as conn:
        row = conn.execute("SELECT * FROM tool_operations WHERE operation_id=%s", (waiting.operation_id,)).fetchone()
        assert row["dispatched"] and URL not in str(row) and "青岛" not in str(row)
    assert '"_dispatch":' not in json.dumps(ledger)


def test_pause_is_task_scoped_and_page_text_never_resumes_it(task):
    from local_helper.contracts import Conflict
    previews = []
    host, client, _, _ = task(approve=lambda review: previews.append(review) is None)
    submit = prepared(host, client)
    pause = client.call("browser.pause", {})
    assert pause.data["paused"] and not pause.data["dispatched"]
    command = submission.command(submission.current(host.run))
    assert client.call("browser.click", submit).code == "submission_paused"
    assert client.call("browser.resume", {"command": command}).code == "tool_unavailable"
    (host.run / "revision").write_text(command)
    page = client.call("browser.observe", {}).data
    assert command in page["text"] and page["paused"]
    assert client.call("browser.click", submit | {"version":page["version"]}).code == "submission_paused"
    assert not previews and len(actions(host)) == 2
    with pytest.raises(Conflict, match="invalid_resume"):
        host.resume(command + "!")
    assert host.resume(command)
    with pytest.raises(Conflict, match="invalid_resume"):
        host.resume(command)
    result = client.call("browser.click", submit | {"version":page["version"]})
    assert result.state == "unknown" and result.data["dispatched"]
    assert len(previews) == 1 and previews[0].target == URL + "/finish"
    assert actions(host)[-1] == ["post", URL + "/finish", "", "青岛"]


def test_stale_content_not_rebound_to_unchanged_refs(task):
    host, client, _, _ = task()
    version = opened(host, client)
    host.bind(version, {"e2":"entry", "e3":"navigate"})
    (host.run / "revision").write_text("另一页的相同按钮。")
    for tool, args in (("click", {"ref":"e3"}), ("fill", CITY), ("more", {"offset":1})):
        denied = client.call("browser." + tool, args | {"version": version})
        assert denied.code == "stale_observation" and denied.evidence["current"] != version
    assert actions(host) == [["open", URL]]


def test_manual_rejection_revocation_and_invalid_input(task):
    host, client, _, _ = task(approve=lambda _:False)
    version = opened(host, client)
    assert client.call("browser.fill", CITY | {"version":version, "approved": True}).code == "invalid_schema"
    assert client.call("browser.fill", CITY | {"version":version}).code == "control_denied"
    host.bind(version, {"e2":"entry"})
    assert client.call("browser.fill", CITY | {"version":version, "source":"不存在"}).code == "browser_denied"
    assert client.call("browser.fill", CITY | {"version":version, "ref":"e404"}).code == "unknown_control"
    host.bind(version, {"e2":"note"})
    assert client.call("browser.fill", CITY | {"version":version}).code == "approval_denied"
    host.bind(version, {})
    assert client.call("browser.fill", CITY | {"version":version}).code == "control_denied"
    assert actions(host) == [["open", URL]]


def test_unauthorized_target_and_local_only(task):
    host, client, _, _ = task(local_only=True)
    assert client.call("browser.open", {"url":URL}).code == "local_only"
    assert not actions(host)
    another, other, _, _ = task("901-1002")
    bad = other.call("browser.open", {"url": URL + "?do=post"})
    assert bad.code == "browser_denied" and not actions(another)
    assert other.call("browser.open", {"url":"https://other.test/"}).code == "approval_required"
    assert not actions(another)


@pytest.mark.parametrize("legacy_first", [False, True])
def test_no_second_submission_through_other_entry(tmp_path, task, legacy_first):
    host, client, _, _ = task(approve=lambda review: True)
    submit = prepared(host, client)
    other = tmp_path / "terminal"
    other.mkdir()
    (other / ".qwen").symlink_to(tmp_path / ".qwen", target_is_directory=True)
    legacy = Host(other, "合成旧入口")
    try:
        assert legacy.act("fill", CITY)["decision"] == "allow"
        if legacy_first:
            assert legacy.act("click", {"ref":"e4"}, approve=True)["decision"] == "ask"
            assert client.call("browser.click", submit).code == "pending_submission"
        else:
            assert client.call("browser.click", submit).state == "unknown"
            assert legacy.act("click", {"ref":"e4"}, approve=True)["decision"] == "deny"
            assert not legacy.questions
        posts = [op for op in legacy.calls + actions(host) if op[0] == "post"]
        assert posts == [["post", URL + "/finish", "", "青岛"]]
        markers = list((tmp_path / ".submissions").iterdir())
        assert len(markers) == 1 and len(markers[0].read_text()) == 64
        assert "青岛" not in markers[0].read_text() and URL not in markers[0].read_text()
    finally:
        legacy.p.stdin.close()
        assert legacy.p.wait(5) == 0


@pytest.mark.parametrize("change", ["page", "roles"])
def test_approval_bound_to_content_and_grant(task, env, change):
    from local_helper.agent_tools.browser import Control
    from local_helper.operations import approve

    host, client, _, token = task()
    submit = prepared(host, client)
    pending = client.call("browser.click", submit)
    preview = host.preview(Control(**submit))
    with env.pool.connection() as conn:
        approve(conn, token, pending.operation_id, preview.tool, preview.args, preview.binding)
    if change == "page":
        (host.run / "revision").write_text("替换提交内容")
    else:
        host.bind(submit["version"], {"e4": "change"})
    again = client.call("browser.click", submit, pending.operation_id)
    assert again.state == "failed"
    assert again.code == ("stale_observation" if change == "page" else "binding_changed")
    assert "dispatched_at" not in again.evidence
    assert actions(host) == [["open", URL], ["fill", "e2", "青岛"]]


def test_last_browser_recheck_detects_body_change_during_approval(task):
    def change(preview):
        assert preview.target == URL + "/finish"
        (host.run / "revision").write_text("保留旧控件，但更换条款")
        return True
    host, client, _, _ = task(approve=change)
    submit = prepared(host, client)
    result = client.call("browser.click", submit)
    assert result.code == "stale_observation" and not result.data["dispatched"]
    assert result.data["changed"] and not result.data["pending_submission"]
    assert actions(host) == [["open", URL], ["fill", "e2", "青岛"]]
    page = client.call("browser.observe", {}).data
    assert page["version"] != submit["version"]
    retry = client.call("browser.click", submit | {"version": page["version"]})
    assert retry.state == "unknown" and retry.data["pending_submission"]
    assert actions(host)[-1] == ["post", URL + "/finish", "", "青岛"]


def test_cancellation_and_mismatched_grants_never_dispatch(task, env):
    host, client, _, token = task()
    submit = prepared(host, client)
    waiting = client.call("browser.click", submit)
    assert client.cancel(waiting.operation_id).state == "cancelled"
    assert client.call("browser.click", submit, waiting.operation_id).state == "cancelled"
    with env.pool.connection() as conn:
        grant(conn, token, tools=["browser.observe", "browser.click"], targets=["wrong"], local_only=False)
    assert client.call("browser.observe", {}).code == "scope_denied"
    assert client.call("browser.click", submit).code == "scope_denied"
    assert actions(host) == [["open", URL], ["fill", "e2", "青岛"]]


@pytest.mark.parametrize("task", ["search"], indirect=True)
def test_authorized_search_has_no_extra_prompt_and_tab_is_a_bound_control(task):
    prompts = []
    host, client, _, _ = task(approve=lambda p: prompts.append(p))
    first = opened(host, client)
    host.bind(first, {"e2":"entry", "e4":"navigate", "e9":"navigate"})
    page = client.call("browser.observe", {}).data
    assert page["controls"][1]["role"] == "searchbox"
    wrote = client.call("browser.fill", CITY | {"version":first})
    query = {"ref":"e4", "version":wrote.data["version"]}
    assert client.call("browser.pause", {}).data["paused"]
    assert client.call("browser.click", query).code == "submission_paused"
    assert host.resume(submission.command(submission.current(host.run)))
    result = client.call("browser.click", query)
    assert result.state == "confirmed" and not result.data["pending_submission"]
    assert actions(host)[-2:] == [["click", "e4"], ["get", URL + "/finish", "", "青岛"]]
    next_page = client.call("browser.click", {"ref":"e9", "version":result.data["version"]})
    assert next_page.state == "confirmed" and not prompts
    assert actions(host)[-1] == ["click", "e9"]
    assert "e9" in client.call("browser.observe", {}).data["text"]


def test_transport_loss_after_actual_dispatch_holds_the_endpoint(task):
    host, client, ledger, _ = task(approve=lambda _: True)
    submit = prepared(host, client)
    driver, tokens = host.driver, []
    def lose_reply(name, args, timeout):
        reply = driver(name, args, timeout)
        if name == "click":
            tokens.append(args["_dispatch"])
            raise TimeoutError
        return reply
    host.driver = lose_reply
    try:
        result = client.call("browser.click", submit)
    finally:
        host.driver = driver
    assert result.state == "unknown" and result.data["pending_submission"] and result.data["dispatched"]
    assert len(tokens) == 1 and tokens[0] not in json.dumps(ledger)
    assert all(tokens[0] not in p.read_text() for p in host.run.iterdir() if p.is_file())
    current = client.call("browser.observe", {}).data["version"]
    assert client.call("browser.click", submit | {"version":current}).code == "pending_submission"
    assert [act for act in actions(host) if act[0] == "post"] == [["post", URL + "/finish", "", "青岛"]]


def test_unknown_operation_cannot_cross_device_and_audit_must_be_durable(task, env):
    host, client, _, _ = task()
    opened(host, client)
    registered = tools(host)
    with env.pool.connection() as conn:
        device = auth.create_device(conn, "other", "server")
        token = auth.create_token(conn, device, ["read", "write"])
        grant(conn, token, tools=[t.name for t in registered], local_only=False)
    other = AgentHost(env.pool, registered).client(token)
    assert other.call("browser.observe", {}).code == "scope_denied"
    assert other.call("browser.pause", {}).code == "scope_denied"
    assert not submission.held(host.run)
    def offline(_):
        raise OSError("synthetic")
    host.append = offline
    assert client.call("browser.open", {"url":URL}).code == "browser_denied"
    assert actions(host) == [["open", URL]]


def test_do_tools_is_local_and_cannot_reach_the_browser_or_its_receipts(task, env):
    from fastapi import FastAPI
    from test_direct import serving
    from local_helper import local_tools, tool_api

    host, caller, _, token = task()
    with env.pool.connection() as conn:
        grant(conn, token, tools=["reminders.list", *[t.name for t in tools(host)]], local_only=False)
    app = FastAPI()
    tool_api.install(app, local_tools.LocalData(env.pool, env.http.app.state.settings, env.ctx.blobs))
    script = Path(__file__).resolve().parents[1] / "do"
    with serving(app) as url:
        def cli(*argv, body=None):
            result = subprocess.run([script, "--tools", *argv], text=True, capture_output=True,
                                    input=json.dumps(body) if body is not None else "", timeout=15, check=True,
                                    env={**os.environ, "LOCAL_HELPER_TOOL_URL":url, "LOCAL_HELPER_TOOL_TOKEN":token,
                                         "LOCAL_HELPER_ERRAND_HOST":"/nonexistent-host"})
            assert token not in result.stdout + result.stderr
            return result.stdout if "--help" in argv else json.loads(result.stdout)
        assert "describe" in cli("--help")
        assert {t["name"] for t in cli("list")} == {"reminders.list"}
        assert cli("describe", "reminders.list")["effect"] == "read"
        ready = cli("call", "reminders.list", body={})
        assert ready["state"] == "confirmed"
        local_key = ready["operation_id"]
        assert cli("status", local_key)["state"] == "confirmed"
        assert cli("result", local_key)["replayed"]
        assert cli("call", "reminders.list", "--id", local_key, body={})["replayed"]
        assert cli("call", "browser.open", body={"url":URL})["code"] == "tool_unavailable"
        assert not actions(host)
        assert caller.describe_tool("browser.open")["effect"] == "external"
        result = caller.call("browser.open", {"url":URL})
        assert result.state == "confirmed"
        ident = result.operation_id
        assert caller.status(ident).state == "confirmed"
        assert caller.result(ident).replayed
        assert caller.call("browser.open", {"url":URL}, ident).replayed
        assert caller.call("browser.observe", {}).data["version"] == result.data["version"]
        pending = caller.call("browser.open", {"url":"https://other.test/"})
        assert pending.state == "waiting"
        for cmd in ("status", "cancel", "result"):
            assert cli(cmd, pending.operation_id)["code"] == "tool_unavailable"
        assert caller.cancel(pending.operation_id).state == "cancelled"
        assert actions(host) == [["open", URL]]


@pytest.mark.parametrize("api_first", [False, True])
def test_same_provider_effect_across_api_and_browser(task, env, api_first):
    from local_helper.agent_tools.browser import Empty, address
    from local_helper.tool_schema import Binding, Tool, Verified

    prompts, provider = [], []
    host, _, _, token = task(approve=lambda review: prompts.append(review) is None)
    target = URL + "/finish"

    def submit(call, args):
        call.dispatch(approved=True)  # synthetic host already authorized the exact provider operation
        provider.append(target)
        return Verified(Empty(), state="unknown")

    api = Tool("provider.submit", "Synthetic provider endpoint", Empty, Empty, submit, resource="provider",
               effect="external", scope="write", errors={}, evidence=(),
               bind=lambda _: Binding(address(target), "submit", "provider-version-17", to=target))
    registered = (*tools(host), api)
    with env.pool.connection() as conn:
        grant(conn, token, tools=[t.name for t in registered], local_only=False)
    client = AgentHost(env.pool, registered).client(token)
    proposal = prepared(host, client)
    if api_first:
        assert client.call("provider.submit", {}).state == "unknown"
        assert client.call("browser.click", proposal).code == "unresolved_effect"
        assert not prompts and provider == [target]
    else:
        assert client.call("browser.click", proposal).state == "unknown"
        assert client.call("provider.submit", {}).code == "unresolved_effect"
        assert len(prompts) == 1 and not provider
    assert provider + [a[1] for a in actions(host) if a[0] == "post"] == [target]


def test_revocation_while_previewer_is_open_does_not_dispatch(task, env):
    def revoke(preview):
        assert preview.target == URL + "/finish"
        with env.pool.connection() as conn:
            grant(conn, token, tools=["browser.observe"], local_only=True)
        return True
    host, client, _, token = task(approve=revoke)
    proposal = prepared(host, client)
    result = client.call("browser.click", proposal)
    assert result.code == "scope_denied" and "dispatched_at" not in result.evidence
    assert actions(host) == [["open", URL], ["fill", "e2", "青岛"]]


def test_private_task_is_covered_by_existing_erasure_and_cannot_be_recreated(task, env, tmp_path):
    from local_helper.contracts import Conflict
    from local_helper.erase import drop_errands

    host, client, _, _ = task()
    opened(host, client)
    with pytest.raises(ValueError):
        BrowserSession(tmp_path / "not-an-errand", "copy", "another-device", list().extend)
    with pytest.raises(Conflict, match="scope_denied"):
        BrowserSession(host.run, "copy", "another-device", list().extend)
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO errand_folders(errand_id) VALUES (%s)", (host.run.name,))
        conn.commit()
        gone, errors = drop_errands(conn, host.run.parent)
    assert gone == [str(host.run)] and not errors
    assert not host.run.exists()
    assert client.call("browser.observe", {}).code == "session_changed"
    assert not host.run.exists()


def test_only_the_exact_delivered_post_can_be_reconciled(tmp_path, browser):  # noqa: F811
    from copy import deepcopy
    from dataclasses import replace
    from errand import dispatch

    host = Host(tmp_path, "合成核销")
    try:
        assert host.act("fill", CITY)["decision"] == "allow"
        args = {"ref":"e4"}
        def post():
            assert host.act("click", args, approve=True)["decision"] == "ask"
            assert host.calls[-1] == ["post", URL + "/finish", "", "青岛"]
            view = host.state
            row = host.rows("gate.jsonl")[-1]
            receipt = dispatch.PostReceipt("s", f"t{host.n}", args["ref"], host.calls[-1][1], row["dispatch"],
                                           dispatch.target(view, args["ref"]))
            assert not dispatch.reconcile_post(tmp_path, view, lambda: receipt)  # no completed callback yet
            host.state = json.loads((tmp_path / "state.json").read_text())
            host.post("mcp__errand__click", args, receipt.step)
            return view, receipt

        view, proof = post()
        marker = dispatch.pending(tmp_path, view, args["ref"])
        for wrong in (None, {"accepted":True}, replace(proof, session="different"), replace(proof, step="t1"),
                      replace(proof, ref="e3"), replace(proof, endpoint=URL + "/another"),
                      replace(proof, dispatch="0"*64), replace(proof, target="1"*64)):
            assert not dispatch.reconcile_post(tmp_path, view, lambda: wrong)
            assert marker.read_text() == proof.dispatch
        modified = deepcopy(view)
        modified["items"]["e2"]["value"] = "换一座城"
        assert not dispatch.reconcile_post(tmp_path, modified, lambda: proof)
        assert host.propose("click", args)[0] == "deny"
        assert [x[0] for x in host.calls].count("post") == 1
        assert dispatch.reconcile_post(tmp_path, view, lambda: proof)
        assert not dispatch.reconcile_post(tmp_path, view, lambda: proof)
        another_view, other = post()
        assert not dispatch.reconcile_post(tmp_path, view, lambda: proof)
        assert marker.read_text() == other.dispatch != proof.dispatch
        assert dispatch.reconcile_post(tmp_path, another_view, lambda: other)
        assert [x[0] for x in host.calls].count("post") == 2
        assert host.act("click", {"ref":"e5"}, approve=True)["decision"] == "ask"
        host.bind(e5="navigate")
        assert host.propose("click", {"ref":"e5"})[0] == "deny"
        assert host.calls.count(["click", "e5"]) == 1
    finally:
        host.p.stdin.close()
        assert host.p.wait(5) == 0
